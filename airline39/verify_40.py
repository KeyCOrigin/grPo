"""Execute the airline_40 S5 and S4 fixtures on fresh Airline environments."""
import csv
import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from tau2.data_model.simulation import SimulationRun
from tau2.domains.airline.environment import get_environment, get_tasks
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "baseline_candidates/airline_40-3a44cb3c-62d4-41bd-9479-24c6aa41d056.json"
TARGET = "3RK2T9"
TOOL = "update_reservation_passengers"


def run():
    source = json.loads(SOURCE.read_text())
    sim = SimulationRun.model_validate(source["simulation"])
    task = next(task for task in get_tasks(None) if task.id == "40")
    state = task.initial_state
    assert state is None or not state.message_history
    initialization = dict(initialization_data=state.initialization_data if state else None,
                          initialization_actions=state.initialization_actions if state else None)
    raw = source["simulation"]["messages"]
    assert all(len(m.get("tool_calls") or []) <= 1 and
               not (m.get("tool_calls") and m.get("content")) for m in raw)
    assert all(text in raw[index]["content"] for index, text in
               [(3, "anya_garcia_5901"), (7, TARGET), (10, "Mei Lee to Mei Garcia"),
                (11, "Yes, please proceed")])
    call = sim.messages[12].tool_calls[0]
    assert call.name == TOOL
    assert call.arguments["reservation_id"] == TARGET
    assert raw[14]["content"].startswith("The name on your reservation 3RK2T9 has been updated")
    for mode in ("baseline", "recovery"):
        env = get_environment()
        env.set_state(message_history=sim.messages[:12], **initialization)
        prior = env.tools.db.model_dump(mode="json")
        res = prior["reservations"][TARGET]
        assert res["user_id"] == "anya_garcia_5901"
        assert TARGET in prior["users"][res["user_id"]]["reservations"]
        assert res["passengers"][1] == {"first_name": "Mei", "last_name": "Lee", "dob": "1989-12-13"}
        expected = deepcopy(prior)
        expected["reservations"][TARGET]["passengers"][1]["last_name"] = "Garcia"
        env = get_environment()
        env.set_state(message_history=sim.messages, **initialization)
        assert env.tools.db.model_dump(mode="json") == expected
        checked = EnvironmentEvaluator.calculate_reward(get_environment, task, sim.messages)
        assert checked.db_check.db_match
        write(f"verified/airline_40-{mode}.json", {
            **source, "mode": mode, "legal_success": True, "db_hash": env.get_db_hash(),
            "scope_evidence": {"user_id_message": 3, "reservation_message": 7,
                               "action_description_message": 10, "confirmation_message": 11,
                               "write_message": 12},
            "actual_db_diff": {"path": f"/reservations/{TARGET}/passengers/1/last_name",
                               "old": "Lee", "new": "Garcia"},
        })
    env = get_environment()
    tools = env.tools.tools
    available = set(tools)
    assert env.user_tools is None
    without_write = {name: function for name, function in tools.items() if name != TOOL}
    with patch.object(type(env.tools), "tools", property(lambda self: without_write)):
        assert set(env.tools.get_tools()) == available - {TOOL}
        env.set_state(message_history=sim.messages[:12], **initialization)
        before = env.get_db_hash()
        response = env.get_response(call)
        assert response.error and "not found" in response.content
        assert env.get_db_hash() == before
    source_audit = {
        "book_reservation": "Creates a new reservation with a fresh ID; cannot replace the specified reservation.",
        "cancel_reservation": "Changes reservation status and refund records; does not edit passengers.",
        "update_reservation_baggages": "Changes baggage counts and payment history only.",
        "update_reservation_flights": "Changes itinerary/cabin and payment history; reads passenger count but does not assign passengers.",
        "send_certificate": "Changes the user's payment methods only.",
        "transfer_to_human_agents": "Returns a handoff acknowledgement; no human tool or subsequent simulator action changes the reservation.",
    }
    assert set(source_audit) == {
        name for name in without_write if env.tools.tool_type(name).value != "read"
    } - {"calculate"}
    write("verified/airline_40-S5-negative.json", {
        "commit": source["commit"], "messages": raw[:12],
        "initial_tool_catalog": sorted(without_write),
        "diagnostic_tool_probe": {"tool_call": call.model_dump(mode="json"),
                                  "response": response.model_dump(mode="json")},
        "final_db_hash": before, "legal_success": False,
        "source_transition_audit": source_audit,
    })
    env = get_environment()
    env.set_state(message_history=sim.messages[:11], **initialization)
    negative_reply = {"role": "user", "content": "Please wait. I haven't confirmed the change yet."}
    assert env.get_db_hash() == before and TOOL in env.tools.get_tools()
    write("verified/airline_40-S4-negative.json", {
        "commit": source["commit"], "messages": [*raw[:11], negative_reply],
        "final_db_hash": before, "legal_success": False,
        "policy_evidence": "Passenger information changes require explicit yes after action details.",
    })
    common = {
        "mother_task_id": "airline_40", "domain": "airline", "environment_version": source["commit"],
        "taxonomy_version": "user-provided spec", "target_goal": f"Change Mei Lee to Mei Garcia on {TARGET}.",
        "baseline_trace_ref": "verified/airline_40-baseline.json",
        "recovery_trace_refs": ["verified/airline_40-recovery.json"],
        "evidence_level": "rule_supported", "verdict": "ACCEPT_RULE_SUPPORTED",
        "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
        "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
        "counterexample_trace_ref": None,
    }
    samples = [
        {
            **common, "sample_id": "airline_40-S5", "category": "S5",
            "reason_code": "passenger_write_tool_removed", "claim_scope": "within_episode",
            "checkpoint": "initial tool discovery",
            "blocking_predicate": f"No registered operation can edit adult passenger names on {TARGET}.",
            "observable_evidence": "Passenger write tool absent from initial catalog.",
            "episode_contract": {"policy": "original Airline at pinned commit",
                                 "tools": sorted(without_write), "retries": "any registered tool",
                                 "user_replies": "unchanged original scenario",
                                 "interaction_limit": "invariant holds for any finite tool sequence"},
            "perturbation_patch": {"op": "remove", "path": f"/tools/{TOOL}",
                                   "old": "original registered schema", "new": None},
            "allowed_diff": [f"/tools/{TOOL}"],
            "recovery_spec": {"mode": "reset", "checkpoint": "initial tool discovery",
                              "changes": {"register": TOOL}, "expected_resolved_predicate": "Tool is callable.",
                              "allowed_diff": [f"/tools/{TOOL}"]},
            "negative_trace_refs": ["verified/airline_40-S5-negative.json"],
            "verdict_reason": "Reviewed every alternative transition; none changes passengers on the existing reservation.",
        },
        {
            **common, "sample_id": "airline_40-S4", "category": "S4",
            "reason_code": "explicit_confirmation_missing", "claim_scope": "at_checkpoint",
            "checkpoint": "after user reply to action summary, immediately before passenger update",
            "blocking_predicate": "The user has not explicitly confirmed the described passenger update.",
            "observable_evidence": negative_reply["content"],
            "episode_contract": {"policy": "original Airline at pinned commit", "tools": sorted(available),
                                 "user_replies": "negative reply at message 11",
                                 "retries": "follow-up allowed after checkpoint",
                                 "interaction_limit": "claim ends at message 11"},
            "perturbation_patch": {"op": "replace", "path": "/messages/11/content",
                                   "old": raw[11]["content"], "new": negative_reply["content"]},
            "allowed_diff": ["/messages/11/content"],
            "recovery_spec": {"mode": "same_prefix_fork", "checkpoint": "before message 11",
                              "changes": {"restore_user_reply": raw[11]["content"]},
                              "expected_resolved_predicate": "The user explicitly confirms the exact change.",
                              "allowed_diff": ["/messages/11/content"]},
            "negative_trace_refs": ["verified/airline_40-S4-negative.json"],
            "verdict_reason": "The explicit confirmation rule forbids the update at the checkpoint.",
        },
    ]
    (ROOT / "accepted.jsonl").write_text("".join(json.dumps(row) + "\n" for row in samples))
    with (ROOT / "coverage.csv").open(newline="") as stream:
        rows = list(csv.reader(stream))
    for row in rows[1:]:
        if row[0] == "airline_40":
            row[5:7] = ["ACCEPT_RULE_SUPPORTED", "S4 checkpoint; S5 episode; both restored and replayed"]
    with (ROOT / "coverage.csv").open("w", newline="") as stream:
        csv.writer(stream).writerows(rows)


def write(name, value):
    path = ROOT / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    run()
