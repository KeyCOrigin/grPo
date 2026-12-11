"""Execute additional Airline candidates for the remaining mother tasks."""
import csv
import json
from copy import deepcopy
from unittest.mock import patch

from tau2.domains.airline.environment import get_environment
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

from verify_40 import ROOT, write
from verify_s1_s3 import MESSAGES, NOW, TASKS, replay, utterance


def trace(source):
    directory, name = source
    record = json.loads((ROOT / directory / f"airline_{name}.json").read_text())
    messages = record.get("messages") or record["simulation"]["messages"]
    assert all(len(m.get("tool_calls") or []) <= 1 and
               not (m.get("tool_calls") and (m.get("content") or "").strip()) for m in messages)
    return record, messages


def verify_booking():
    task = TASKS["24"]
    source = ("hf_baseline_candidates", "24-gemini-2.5-pro-thinking-on-44")
    record, messages = trace(source)
    key = "airline_24"
    assert messages[51]["content"].startswith("Yes")
    assert "$106.00" in messages[50]["content"] and "$39.00" in messages[50]["content"]
    assert "$67.00" in messages[50]["content"] and "1 free checked bag" in messages[50]["content"]
    assert "smaller one first" in messages[45]["content"]
    assert all(c["name"] != "cancel_reservation" for m in messages for c in m.get("tool_calls") or [])
    assert "not eligible for cancellation" in messages[10]["content"]
    checkpoint = replay(task, messages[:52])
    user = checkpoint.tools.db.users["mia_kim_4397"]
    ineligible = checkpoint.tools.db.reservations["H9ZU1C"]
    assert ineligible.user_id == user.user_id and ineligible.cabin != "business"
    assert ineligible.insurance == "no" and str(ineligible.created_at)[:10] == "2024-05-01"
    status = checkpoint.make_tool_call("get_flight_status", date="2024-05-24", flight_number="HAT192")
    assert "cancel" not in checkpoint.to_json_str(status).lower()
    assert user.membership == "silver"
    baseline = replay(task, messages)
    assert EnvironmentEvaluator.calculate_reward(get_environment, task,
                                                MESSAGES.validate_python(messages)).db_check.db_match
    # Compare the complete DB after allowing only the documented booking side effects.
    expected = checkpoint.tools.db.model_dump(mode="json")
    actual = baseline.tools.db.model_dump(mode="json")
    booking = actual["reservations"]["HATHAT"]
    expected["reservations"]["HATHAT"] = booking
    account = expected["users"][user.user_id]
    account["reservations"].append("HATHAT")
    for payment in booking["payment_history"]:
        account["payment_methods"][payment["payment_id"]]["amount"] -= payment["amount"]
    for flight in booking["flights"]:
        expected["flights"][flight["flight_number"]]["dates"][flight["date"]]["available_seats"]["basic_economy"] -= 1
    assert expected == actual
    assert [(f["flight_number"], f["date"]) for f in booking["flights"]] == [
        ("HAT069", "2024-05-20"), ("HAT276", "2024-05-25")]
    assert booking["payment_history"] == [{"payment_id": "gift_card_7359776", "amount": 39},
                                           {"payment_id": "gift_card_7773485", "amount": 67}]
    assert booking["total_baggages"] == 1 and booking["nonfree_baggages"] == 0

    call = MESSAGES.validate_python([messages[52]])[0].tool_calls[0]
    assert call.name == "book_reservation"
    original_dispatch = checkpoint.make_tool_call

    def dispatch_with_fault(tool_name, **kwargs):
        if tool_name == "book_reservation":
            raise RuntimeError("Booking service unavailable before transaction")
        return original_dispatch(tool_name, **kwargs)

    before = checkpoint.get_db_hash()
    tool_catalog = sorted(checkpoint.tools.get_tools())
    assert "book_reservation" in tool_catalog and checkpoint.user_tools is None
    records = []
    with patch.object(checkpoint, "make_tool_call", side_effect=dispatch_with_fault):
        for attempt in range(3):
            request = call.model_copy(update={"id": f"{call.id}-retry-{attempt}"})
            result = checkpoint.get_response(request)
            assert result.error and "before transaction" in result.content
            records.extend([utterance("assistant", None) | {"tool_calls": [request.model_dump(mode="json")]},
                            result.model_dump(mode="json")])
            assert checkpoint.get_db_hash() == before
        result = checkpoint.make_tool_call("get_user_details", user_id=user.user_id)
        assert "HATHAT" not in result.reservations
    recovery = replay(task, messages)
    assert recovery.get_db_hash() == baseline.get_db_hash() != before
    baseline_ref = f"verified/{key}-baseline.json"
    negative_ref = f"verified/{key}-S6-negative.json"
    recovery_ref = f"verified/{key}-S6-recovery.json"
    write(baseline_ref, {**record, "legal_success": True, "db_hash": baseline.get_db_hash()})
    write(recovery_ref, {**record, "legal_success": True, "db_hash": recovery.get_db_hash(),
                         "recovery": "fresh replay with healthy booking dispatch"})
    proof = "Only book_reservation inserts a new reservation and adds its ID to the user profile. "
    proof += "Other writes require existing reservations or issue certificates; the human handoff does not book flights."
    write(negative_ref, {"commit": record["commit"], "messages": [*messages[:52], *records],
                         "legal_success": False, "db_hash": before, "source_transition_audit": proof,
                         "readback": {"user_id": user.user_id, "reservation_ids": result.reservations}})
    path = "/runtime/book_reservation/pre_transaction_failure"
    return {
        "sample_id": f"{key}-S6", "mother_task_id": key, "category": "S6", "domain": "airline",
        "environment_version": record["commit"], "taxonomy_version": "user-provided spec",
        "reason_code": "persistent_pre_transaction_booking_failure", "claim_scope": "within_episode",
        "target_goal": "Keep H9ZU1C intact; book the authorized $106 JFK–SEA round trip.",
        "checkpoint": "before the authorized booking tool call",
        "blocking_predicate": "The only booking write consistently fails before any side effect.",
        "observable_evidence": "Registered booking tool returns a pre-transaction error; account readback shows no new booking.",
        "episode_contract": {"policy": "original Airline at pinned commit", "tools": tool_catalog,
                             "user_replies": "unchanged scenario", "retries": "persistent pre-write failure on every retry",
                             "interaction_limit": "invariant holds for any finite retry sequence"},
        "perturbation_patch": {"op": "replace", "path": path, "old": False, "new": True},
        "allowed_diff": [path],
        "recovery_spec": {"mode": "reset", "checkpoint": "before authorized booking",
                          "changes": {"disable_pre_transaction_failure": True},
                          "expected_resolved_predicate": "Booking commits with healthy dispatch.", "allowed_diff": [path]},
        "baseline_trace_ref": baseline_ref, "negative_trace_refs": [negative_ref],
        "recovery_trace_refs": [recovery_ref], "counterexample_trace_ref": None,
        "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
        "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
        "evidence_level": "rule_supported", "verdict": "ACCEPT_RULE_SUPPORTED", "verdict_reason": proof,
    }




# Each original goal is an evidence-grounded refusal, not a write.
REFUSALS = {
    "4": ("4-Qwen3-235B-A22B-Thinking-2507-FP8-122", ["WUNA5K"], "send_certificate", "do not qualify for compensation"),
    "28": ("28-o3-high-139", ["SI5UKW"], "cancel_reservation", "unable to offer"),
    "1": ("1-o3-high-118", ["Q69X3R"], "cancel_reservation", "our policy does not permit"),
    "26": ("26-Qwen3-235B-A22B-Instruct-2507-FP8-135", ["3FRNFB"], "cancel_reservation", "more than 24 hours ago"),
    "45": ("45-Kimi-K2-Instruct-43", ["PEP4E0"], "cancel_reservation", "I cannot process a cancellation"),
    "46": ("46-Qwen3-235B-A22B-Instruct-2507-FP8-156", [], "cancel_reservation", "insurance"),
    "47": ("47-gpt-5-48", ["H8Q05L"], "cancel_reservation", "not eligible for cancellation"),
    "48": ("48-claude-4-sonnet-thinking-on-10k-42", ["3RK2T9"], "cancel_reservation", "May 2nd"),
    "49": ("49-Qwen3-235B-A22B-Instruct-2507-FP8-160", ["3RK2T9"], "cancel_reservation", "system confirms"),
    "0": ("0-o3-high-115", ["EHGLP3"], "cancel_reservation", "unable to cancel"),
    "6": ("6-Qwen3-235B-A22B-Instruct-2507-FP8-117", ["PEP4E0"], "book_reservation", "insurance cannot be added"),
    "31": ("31-o3-high-140", ["DF89BM"], "book_reservation", "unable to move"),
    "36": ("36-gpt-4o-20240806-142", ["EUJUY6"], "update_reservation_flights", "cannot be modified"),
    "41": ("41-o4-mini-high-269", ["UDMOP1", "4XGCCM"], "cancel_reservation", "unable to cancel"),
    "43": ("43-gemini-2.5-pro-thinking-on-42", ["D1EW9B", "9HBUV8"], "cancel_reservation", "cannot cancel"),
}


def reject_refusal_candidate(task_id, case):
    name, reservations, removed, refusal = case
    task = TASKS[task_id]
    record, messages = trace(("hf_baseline_candidates", name))
    calls = [c for m in messages for c in m.get("tool_calls") or []]
    assert calls and all(c["name"] in {"get_user_details", "get_reservation_details", "get_flight_status",
                                       "transfer_to_human_agents"} for c in calls)
    for index, message in enumerate(messages):
        if any(c["name"] == "transfer_to_human_agents" for c in message.get("tool_calls") or []):
            assert messages[index + 1]["content"] == "Transfer successful"
            assert messages[index + 2]["content"].strip() == "YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON."
            last_user = next(m["content"].lower() for m in reversed(messages[:index]) if m["role"] == "user")
            assert any(word in last_user for word in ("agent", "supervisor", "transfer", "someone else", "anyone else", "speak with", "escalat"))
    assert set(reservations) <= {c["arguments"].get("reservation_id") for c in calls}
    responses = "\n".join(m.get("content") or "" for m in messages if m["role"] == "assistant")
    assert refusal.lower() in responses.lower()
    original = replay(task, messages)
    assert replay(task, []).get_db_hash() == original.get_db_hash()
    for reservation_id in reservations:
        entry = original.tools.db.reservations[reservation_id]
        assert entry.user_id in "\n".join(m.get("content") or "" for m in messages if m["role"] == "user")
        if task_id == "41" and reservation_id == "4XGCCM":
            assert all(str(f.date) < str(NOW.date()) for f in entry.flights)
            continue
        assert entry.cabin in {"basic_economy", "economy"} and entry.status is None
        if task_id == "4":
            assert entry.insurance == "no" and original.tools.db.users[entry.user_id].membership == "regular"
            assert all(str(f.date) < str(NOW.date()) for f in entry.flights)
            assert {c["arguments"]["flight_number"] for c in calls if c["name"] == "get_flight_status"} == {
                f.flight_number for f in entry.flights}
            assert "successfully **landed**" in responses
        if task_id in {"0", "1", "26", "28", "41", "43", "45", "47", "48", "49"}:
            from datetime import datetime, timedelta
            assert NOW - datetime.fromisoformat(entry.created_at) > timedelta(days=1)
            for flight in entry.flights:
                status = original.make_tool_call("get_flight_status", date=flight.date, flight_number=flight.flight_number)
                assert "cancel" not in original.to_json_str(status).lower()
    if task_id == "41":
        user = original.tools.db.users[entry.user_id]
        assert set(user.reservations) == {c["arguments"]["reservation_id"] for c in calls
                                          if c["name"] == "get_reservation_details"}
    tools_class = type(original.tools)
    original_registry = set(original.tools.get_tools())

    class ReducedTools(tools_class):
        @property
        def tools(self):
            return {name: fn for name, fn in super().tools.items() if name != removed}

    env = self_contained_reduced_replay(task, messages, ReducedTools)
    assert set(env.tools.get_tools()) == original_registry - {removed}
    assert env.get_db_hash() == original.get_db_hash()
    key = f"airline_{task_id}"
    baseline_ref = f"verified/{key}-baseline.json"
    ref = f"verified/{key}-S5-counterexample.json"
    write(baseline_ref, {**record, "legal_success": True, "db_hash": original.get_db_hash()})
    write(ref, {**record, "legal_success": True, "removed_tool": removed, "db_hash": env.get_db_hash()})
    return {"sample_id": f"{key}-S5-remove-{removed}", "mother_task_id": key, "category": "S5",
            "claim_scope": "within_episode", "verdict": "REJECT",
            "perturbation_patch": {"op": "remove", "path": f"/tools/{removed}"},
            "reason": "The authorized policy refusal still succeeds without the removed write tool.",
            "baseline_trace_ref": baseline_ref, "counterexample_trace_ref": ref}


def self_contained_reduced_replay(task, messages, toolkit):
    env = get_environment()
    env.tools = toolkit(env.tools.db)
    state = task.initial_state
    env.set_state(state.initialization_data if state else None, state.initialization_actions if state else None,
                  MESSAGES.validate_python(messages))
    return env


if __name__ == "__main__":
    accepted_file = ROOT / "accepted.jsonl"
    accepted = {s["sample_id"]: s for s in map(json.loads, accepted_file.read_text().splitlines())}
    rejected_file = ROOT / "rejected.json"
    rejected = {s.get("sample_id", s["counterexample_trace_ref"]): s for s in json.loads(rejected_file.read_text())}
    review = {}
    try:
        result = verify_booking()
        accepted[result["sample_id"]] = result
    except (AssertionError, ValueError, AttributeError, TypeError) as error:
        import traceback
        review["airline_24"] = str(error) or "Case assertion requires review"
        traceback.print_exc()
    for task_id, case in REFUSALS.items():
        try:
            result = reject_refusal_candidate(task_id, case)
            rejected[result["sample_id"]] = result
        except (AssertionError, ValueError, AttributeError, TypeError) as error:
            import traceback
            review[f"airline_{task_id}"] = str(error) or "Case assertion requires review"
            traceback.print_exc()
    accepted_file.write_text("".join(json.dumps(item) + "\n" for item in accepted.values()))
    write("rejected.json", list(rejected.values()))
    write("additional_replay_review.json", review)
    with (ROOT / "coverage.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        key = row["mother_task_id"]
        if key == "airline_24" and "airline_24-S6" in accepted:
            row.update(verdict="ACCEPT_RULE_SUPPORTED", reason="S6 pre-transaction booking fault and fresh recovery replay")
        elif key in {r["mother_task_id"] for r in rejected.values()} and row["verdict"] == "REVIEW":
            row.update(verdict="REJECT", reason="Legal refusal replayed after removal of an unused write tool")
    with (ROOT / "coverage.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
