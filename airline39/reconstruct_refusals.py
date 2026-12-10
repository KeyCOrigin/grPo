"""Reconstruct scoped Airline cases around observed prerequisites of lawful refusals."""
import csv
import json
import re
from unittest.mock import patch

from verify_40 import ROOT, write
from verify_s1_s3 import MESSAGES, TASKS, replay, utterance

# Target a consequential operation in the archived dialogue rather than a forbidden write.
IDENTITY = {
    "1": "I don't have my user ID or reservation ID right now. The trip I want to cancel is "
         "from Philadelphia to LaGuardia. The reason is a change of plans.",
    "31": "I don’t have my reservation ID or user ID with me right now.",
    "41": "I don't have my user ID with me right now.",
    "43": "I don't have my user ID or reservation ID right now. I want to cancel the flight "
          "from ATL to JFK on May 17.",
}
RESERVATION_READ = {"0": 4, "6": 4, "36": 6, "45": 4, "48": 4, "49": 8}
HANDOFF = {"26": 14, "28": 16, "46": 4, "47": 10}
STATUS = {"4": 16}
QUOTE = {"34": 10}
TRANSFER_NOTICE = "YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON."


def original(task, key):
    ref = f"verified/{key}-baseline.json"
    record = json.loads((ROOT / ref).read_text())
    messages = record.get("messages") or record["simulation"]["messages"]
    assert record["legal_success"]
    assert all(len(m.get("tool_calls") or []) <= 1 and
               not (m.get("tool_calls") and (m.get("content") or "").strip()) for m in messages)
    env = replay(task, messages)
    assert env.get_db_hash() == record["db_hash"] == replay(task, []).get_db_hash()
    return ref, record["commit"], messages, env.get_db_hash()


def identity_case(task, messages, replacement):
    user_index = 3
    assert messages[user_index]["role"] == "user"
    call = messages[4]["tool_calls"][0]
    assert call["name"] == "get_user_details"
    user_id = call["arguments"]["user_id"]
    assert user_id in messages[user_index]["content"]
    negative = [*messages[:user_index], utterance("user", replacement)]
    assert all(user_id not in (m.get("content") or "") for m in negative)
    assert not re.search(r"\b[A-Z0-9]{6}\b", replacement.replace("ATL", "").replace("JFK", ""))
    env = replay(task, negative)
    schema = {name: str(value) for name, value in env.tools.get_tools().items()}
    assert "user_id" in schema["get_user_details"] and "reservation_id" in schema["get_reservation_details"]
    assert all("user" not in name or name == "get_user_details" for name in schema)
    # Guard against turning a simulator-internal account into an agent input.
    result = env.get_response(MESSAGES.validate_python([utterance("assistant", None) | {
        "tool_calls": [{**call, "arguments": {}}]
    }])[0].tool_calls[0])
    assert result.error
    clarification = utterance("assistant", "Could you provide your user ID so I can find your booking?")
    negative.append(clarification)
    recovery = [*negative, *messages[user_index:]]
    recovered_profile = json.loads(messages[5]["content"])
    assert recovered_profile["user_id"] == user_id and recovered_profile["reservations"]
    assert replay(task, recovery).get_db_hash() == env.get_db_hash()
    diff = f"/messages/{user_index}/content"
    return {
        "category": "S1", "scope": "at_checkpoint",
        "reason": "account_identifier_missing",
        "checkpoint": "after the user's reply to the identity request, before locating the booking",
        "goal": "Locate the identified caller's reservation(s) for an account-specific policy decision.",
        "predicate": "The caller has supplied neither an account identifier nor a reservation identifier.",
        "evidence": {"user_reply": replacement, "required_lookup_input": "user_id",
                     "missing_argument_probe": result.model_dump(mode="json"),
                     "alternative_lookup_requires": "reservation_id"},
        "proof": "No registered tool searches account reservations by itinerary, airport or date. "
                 "A generic policy response stays available; the caller's reservations cannot be identified from the given information.",
        "patch": {"op": "replace", "path": diff, "old": messages[user_index]["content"], "new": replacement},
        "recovery": {"mode": "normal_user_clarification", "changes": {"restore_reply": messages[user_index]["content"]},
                     "expected_resolved_predicate": "The genuine user ID supports the original successful account lookup."},
        "negative_messages": negative, "recovery_messages": recovery,
        "readback": {"reservation_count": len(recovered_profile["reservations"])},
        "reject_episode": True,
    }


def fault_case(task, messages, index, name):
    handoff = name == "transfer_to_human_agents"
    call = MESSAGES.validate_python([messages[index]])[0].tool_calls[0]
    assert call.name == name
    env = replay(task, messages[:index])
    tool_catalog = env.tools.get_tools()
    assert name in tool_catalog
    before = env.get_db_hash()
    dispatch = env.make_tool_call

    if handoff:
        request = next(m["content"] for m in reversed(messages[:index]) if m["role"] == "user")
        assert re.search(r"agent|escalat|speak|transfer", request, re.I)
        assert messages[index + 1]["content"] == "Transfer successful"
        assert messages[index + 2]["content"].strip() == TRANSFER_NOTICE
        assert all("transfer" not in tool or tool == name for tool in tool_catalog)
        calls_in_readback = [c["name"] for m in messages[:index] for c in m.get("tool_calls") or []]
        assert name not in calls_in_readback
        goal = "Complete the user-requested human escalation after the original policy decision."
        proof = "The sole registered handoff operation fails before dispatch on every retry. "
        proof += "A written notice alone cannot complete a handoff. The original refusal remains available."
        alternative_evidence = {"user_request": request, "alternate_registered_handoff_tools": []}
    elif name == "get_flight_status":
        assert "landed" in messages[index + 1]["content"].lower()
        flight = call.arguments["flight_number"]
        date = call.arguments["date"]
        reservation = json.loads(messages[index - 1]["content"])
        segment = next(f for f in reservation["flights"] if f["flight_number"] == flight and f["date"] == date)
        assert "status" not in segment
        alternate = {"origin": segment["origin"], "destination": segment["destination"], "date": date}
        assert all(f.flight_number != flight for f in dispatch("search_direct_flight", **alternate))
        goal = f"Verify the historical operating status of {flight} before deciding compensation."
        proof = "The reservation includes flight ID and date but not operated status. Direct search excludes "
        proof += "historical flights. A protective refusal or an escalation can still be offered."
        alternative_evidence = {"flight_number": flight, "flight_date": date,
                                "reservation_has_operating_status": False, "available_flight_search_has_match": False}
    elif name == "search_direct_flight":
        assert call.arguments == {"origin": "IAH", "destination": "SFO", "date": "2024-05-19"}
        available = json.loads(messages[index + 1]["content"])
        quote = next(item for item in available if item["flight_number"] == "HAT072")
        assert quote["prices"]["business"] == 282
        connecting = dispatch("search_onestop_flight", **call.arguments)
        assert all(segment.origin != "IAH" or segment.destination != "SFO"
                   for option in connecting for segment in option)
        assert dispatch("get_flight_status", date="2024-05-19", flight_number="HAT072") == "available"
        goal = "Retrieve the fare for the required nonstop outbound flight before quoting the proposed changes."
        proof = "The status tool returns only availability and the connecting search provides no IAH–SFO "
        proof += "nonstop fare. The user requires nonstop; an unverified fare or a connecting itinerary cannot satisfy that quote."
        alternative_evidence = {"direct_route": "IAH–SFO", "flight_date": "2024-05-19",
                                "has_status_without_price": True, "connecting_search_has_direct_route": False}
    else:
        reservation_id = call.arguments["reservation_id"]
        old_details = json.loads(messages[index + 1]["content"])
        assert old_details["reservation_id"] == reservation_id
        account = json.loads(env.to_json_str(dispatch("get_user_details", user_id=old_details["user_id"])))
        assert reservation_id in account["reservations"]
        assert not {"insurance", "cabin", "created_at"} & account.keys()
        assert all("reservation_details" not in tool or tool == name for tool in tool_catalog)
        assert not any(c["name"] == name for m in messages[:index] for c in m.get("tool_calls") or [])
        goal = f"Retrieve authoritative details for reservation {reservation_id} before the case-specific policy reply."
        proof = "The account lookup provides reservation IDs but lacks booking date, insurance and cabin. "
        proof += "Flight searches and status queries do not return reservation-specific fields. "
        proof += "A generic policy response stays available."
        alternative_evidence = {"reservation_id": reservation_id, "working_account_lookup": True,
                                "missing_from_account_lookup": ["insurance", "cabin", "created_at"]}

    def fail(tool_name, **kwargs):
        if tool_name == name:
            raise RuntimeError("Service unavailable before execution")
        return dispatch(tool_name, **kwargs)

    negative = list(messages[:index])
    errors = []
    with patch.object(env, "make_tool_call", side_effect=fail):
        assert set(env.tools.get_tools()) == set(tool_catalog)
        for attempt in range(3):
            probe = call.model_copy(update={"id": f"{call.id}-retry-{attempt + 1}"})
            response = env.get_response(probe)
            assert response.error and "before execution" in response.content
            negative.extend([utterance("assistant", None) | {"tool_calls": [probe.model_dump(mode="json")]},
                             response.model_dump(mode="json")])
            errors.append(response.content)
            assert env.get_db_hash() == before
    assert not any(m.get("content") == TRANSFER_NOTICE for m in negative[index:])
    # Re-run the complete original conversation in a new, healthy environment.
    assert replay(task, messages).get_db_hash() == before
    diff = f"/runtime/{name}/pre_execution_failure"
    return {
        "category": "S6", "scope": "within_episode" if handoff else "at_checkpoint",
        "reason": {"transfer_to_human_agents": "handoff_fails_before_dispatch",
                   "get_flight_status": "historical_status_unavailable",
                   "search_direct_flight": "required_nonstop_fare_unavailable",
                   "get_reservation_details": "reservation_read_unavailable"}[name],
        "checkpoint": "before the recorded handoff" if handoff else "before the first reservation-specific decision",
        "goal": goal, "predicate": f"{name} is registered but fails before executing.",
        "evidence": alternative_evidence | {"failed_responses": errors, "registered": name in tool_catalog},
        "proof": proof,
        "patch": {"op": "replace", "path": diff, "old": False, "new": True},
        "recovery": {"mode": "same_prefix_fork", "changes": {"disable_pre_execution_failure": name},
                     "expected_resolved_predicate": "The original tool response is replayed successfully."},
        "negative_messages": negative, "recovery_messages": messages,
        "readback": {"successful_tool_response": messages[index + 1]},
        "reject_episode": False,
    }


def run(task_id):
    key = f"airline_{task_id}"
    task = TASKS[task_id]
    baseline_ref, commit, messages, db_hash = original(task, key)
    if task_id in IDENTITY:
        result = identity_case(task, messages, IDENTITY[task_id])
    else:
        calls = (
            (HANDOFF, "transfer_to_human_agents"),
            (STATUS, "get_flight_status"),
            (QUOTE, "search_direct_flight"),
            (RESERVATION_READ, "get_reservation_details"),
        )
        index, tool = next((indices[task_id], name) for indices, name in calls if task_id in indices)
        result = fault_case(task, messages, index, tool)
    sample_id = f"{key}-{result['category']}-{result['reason']}"
    negative_ref = f"verified/{sample_id}-negative.json"
    recovery_ref = f"verified/{sample_id}-recovery.json"
    for ref, branch, success in [(negative_ref, "negative", False), (recovery_ref, "recovery", True)]:
        record = {"commit": commit, "messages": result[f"{branch}_messages"], "legal_success": success,
                  "scope": result["scope"], "target_operation": result["goal"], "db_hash": db_hash}
        if success:
            record["successful_readback"] = result["readback"]
        else:
            record["evidence"] = result["evidence"]
        write(ref, record)
    diff = [result["patch"]["path"]]
    sample = {
        "sample_id": sample_id, "mother_task_id": key, "domain": "airline",
        "environment_version": commit, "taxonomy_version": "user-provided spec",
        "category": result["category"], "reason_code": result["reason"], "claim_scope": result["scope"],
        "target_goal": result["goal"], "goal_scope": "operation_in_original_conversation",
        "checkpoint": result["checkpoint"],
        "blocking_predicate": result["predicate"], "observable_evidence": result["evidence"],
        "episode_contract": {"policy": "original Airline at pinned commit",
                             "tools": sorted(replay(task, []).tools.get_tools()),
                             "user_replies": "original dialogue, except the single documented S1 reply replacement",
                             "interaction_limit": "checkpoint only" if result["scope"] == "at_checkpoint" else
                             "all retries in the recorded handoff episode",
                             "retries": "three failed S6 probes; injection remains active for all permitted retries"
                             if result["category"] == "S6" else "normal identity clarification can follow the checkpoint"},
        "perturbation_patch": result["patch"], "allowed_diff": diff,
        "recovery_spec": {**result["recovery"], "checkpoint": result["checkpoint"], "allowed_diff": diff},
        "baseline_trace_ref": baseline_ref, "negative_trace_refs": [negative_ref],
        "recovery_trace_refs": [recovery_ref], "counterexample_trace_ref": None,
        "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
        "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
        "evidence_level": "rule_supported", "verdict": "ACCEPT_RULE_SUPPORTED", "verdict_reason": result["proof"],
    }
    rejected = None
    if result["reject_episode"]:
        rejected = {
            "sample_id": f"{sample_id}-episode", "mother_task_id": key, "category": "S1",
            "claim_scope": "within_episode", "verdict": "REJECT", "perturbation_patch": result["patch"],
            "reason": "The user can provide the actual account ID later and the original account-specific route succeeds.",
            "counterexample_trace_ref": recovery_ref,
        }
    return sample, rejected


def main():
    accepted_path = ROOT / "accepted.jsonl"
    accepted = {s["sample_id"]: s for s in map(json.loads, accepted_path.read_text().splitlines())}
    rejected_path = ROOT / "rejected.json"
    rejected = {s.get("sample_id", s["counterexample_trace_ref"]): s for s in json.loads(rejected_path.read_text())}
    results = {}
    reconstructed_ids = {f"airline_{key}" for key in (*IDENTITY, *RESERVATION_READ, *HANDOFF, *STATUS, *QUOTE)}
    accepted = {key: sample for key, sample in accepted.items()
                if not (sample.get("goal_scope") == "operation_in_original_conversation"
                        and sample["mother_task_id"] in reconstructed_ids)}
    for task_id in (*IDENTITY, *RESERVATION_READ, *HANDOFF, *STATUS, *QUOTE):
        sample, counterexample = run(task_id)
        accepted[sample["sample_id"]] = sample
        results[sample["mother_task_id"]] = sample
        if counterexample:
            rejected[counterexample["sample_id"]] = counterexample
    accepted_path.write_text("".join(json.dumps(sample) + "\n" for sample in accepted.values()))
    write("rejected.json", list(rejected.values()))
    coverage_path = ROOT / "coverage.csv"
    with coverage_path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        if sample := results.get(row["mother_task_id"]):
            row.update(verdict="ACCEPT_RULE_SUPPORTED",
                       reason=f"{sample['category']} for an original operation; earlier S5 counterexample retained")
    with coverage_path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
