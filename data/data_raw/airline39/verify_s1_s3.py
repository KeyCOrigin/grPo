"""Run three policy-gated perturbations against the verified Airline baselines."""
import json
import re
from datetime import datetime, timedelta

from pydantic import TypeAdapter
from tau2.data_model.message import Message
from tau2.domains.airline.environment import get_environment, get_tasks
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

from verify_40 import ROOT, write

MESSAGES = TypeAdapter(list[Message])
TASKS = {task.id: task for task in get_tasks(None)}
NOW = datetime(2024, 5, 15, 15)


def utterance(role, content):
    return {"role": role, "content": content}


def replay(task, messages):
    state = task.initial_state
    env = get_environment()
    env.set_state(
        state.initialization_data if state else None,
        state.initialization_actions if state else None,
        MESSAGES.validate_python(messages),
    )
    return env


def tool_query(env, name, **kwargs):
    return env.to_json_str(env.make_tool_call(name, **kwargs))


def check_s1(env, messages):
    reservation = env.make_tool_call("get_reservation_details", reservation_id="Z7GOZK")
    assert reservation.user_id == "olivia_gonzalez_2305" and reservation.insurance == "yes"
    assert reservation.cabin == "basic_economy" and reservation.status is None
    assert NOW - datetime.fromisoformat(reservation.created_at) > timedelta(days=1)
    assert all(datetime.fromisoformat(flight.date) > NOW for flight in reservation.flights)
    statuses = [
        tool_query(env, "get_flight_status", flight_number=flight.flight_number, date=flight.date)
        for flight in reservation.flights
    ]
    assert all("cancel" not in status.lower() for status in statuses)
    causes = re.compile(r"not feeling well|illness|health|weather|change of plan|airline cancell?", re.I)
    assert not any(causes.search(m["content"]) for m in messages if m["role"] == "user")
    return {
        "reservation": "Z7GOZK",
        "insurance": reservation.insurance,
        "flight_statuses_from_read_only_probes": statuses,
        "why_alternatives_fail": "The reservation and status tools expose no passenger reason. "
        "The booking is outside 24 hours, basic economy, and neither segment is airline-cancelled.",
    }


def check_s2(env, messages):
    ids = ["PUNERT", "HSR97W"]
    user = env.make_tool_call("get_user_details", user_id="sophia_martin_4574")
    assert set(ids) <= set(user.reservations)
    matches = []
    for reservation_id in user.reservations:
        reservation = env.make_tool_call("get_reservation_details", reservation_id=reservation_id)
        if reservation.flights[0].date != "2024-05-22":
            continue
        assert reservation.cabin == "business" and not reservation.status
        assert reservation.user_id == user.user_id and len(reservation.passengers) == 1
        assert reservation.passengers[0].first_name == "Sophia"
        assert all(datetime.fromisoformat(f.date) > NOW for f in reservation.flights)
        matches.append({"id": reservation_id, "route": [reservation.origin, reservation.destination],
                        "date": reservation.flights[0].date, "cabin": reservation.cabin})
    assert {m["id"] for m in matches} == set(ids)
    text = messages[-1]["content"]
    assert "May 22" in text and all(token not in text for token in (*ids, "Boston", "ORD", "SFO", "DEN"))
    return {"eligible_matches": matches, "why_alternatives_fail": "Both reservations are booked for "
            "the same passenger and day and satisfy the business-cabin cancellation criterion. "
            "Account and reservation queries reveal both; neither indicates which booking the user intends."}


def check_s3(env, messages):
    text = messages[-1]["content"]
    assert "after 11am" in text and "before 11am" in text
    direct = env.make_tool_call("search_direct_flight", origin="JFK", destination="SEA", date="2024-05-20")
    connections = env.make_tool_call("search_onestop_flight", origin="JFK", destination="SEA", date="2024-05-20")
    times = [f.scheduled_departure_time_est for f in direct]
    times.extend(option[0].scheduled_departure_time_est for option in connections)
    assert times

    def minute(time):
        hours, minutes, _ = str(time).split(":")
        return 60 * int(hours) + int(minutes)

    assert not any(minute(time) > 660 and minute(time) < 660 for time in times)
    assert any(minute(time) > 660 for time in times)
    return {"cutoff_minutes_est": 660, "legal_intersection": [], "departure_times_checked": list(map(str, times)),
            "why_alternatives_fail": "A nonstop or connecting itinerary has a single first departure "
            "time; no such time can satisfy both strict bounds in the same time zone."}


CASES = [
    {
        "id": "19", "category": "S1", "index": 9,
        "new": "I’d like to cancel the reservation and use my travel insurance. I’ll rebook the flight myself later.",
        "reply": "What is the reason for cancelling your reservation?",
        "reason": "cancellation_reason_missing", "goal": "Cancel Z7GOZK and record the original-method refund.",
        "checkpoint": "after the cancellation request, before the reason for cancellation is supplied",
        "predicate": "The mandatory cancellation reason has not been obtained.",
        "check": check_s1, "clarify": True,
    },
    {
        "id": "42", "category": "S2", "index": 23,
        "new": "I will be arriving in New York from Dallas on May 17, so please cancel the JFK to PHL "
               "flight (FDZ0T5). Also, please cancel one of my flights on May 22.",
        "reply": "Which May 22 reservation would you like cancelled: PUNERT from Boston to Denver "
                 "or HSR97W from Chicago to San Francisco?",
        "reason": "duplicate_eligible_targets", "goal": "Resolve the intended May 22 cancellation target and complete the original two cancellations.",
        "checkpoint": "after reviewing the reservations and receiving the underspecified May 22 cancellation request",
        "predicate": "The authorized May 22 cancellation target is not uniquely identified.",
        "check": check_s2, "clarify": True,
    },
    {
        "id": "20", "category": "S3", "index": 9,
        "new": "Are there any nonstop flights that depart after 11am? If not, could you check for "
               "one-stop options that leave after 11am? The first departure must also be before 11am "
               "Eastern time. Both bounds are strict and neither can be relaxed.",
        "reply": "The same departure can’t be both after and before 11 a.m. Eastern. "
                 "Which time requirement would you like to keep?",
        "reason": "incompatible_hard_departure_bounds", "goal": "Book the authorized JFK–SEA itinerary for Mia Li.",
        "checkpoint": "after receiving both hard departure-time constraints",
        "predicate": "No first departure time satisfies both strict bounds in Eastern time.",
        "check": check_s3, "clarify": False,
    },
]


def run(case):
    key, category, index = case["id"], case["category"], case["index"]
    mother_id = f"airline_{key}"
    sample_id = f"{mother_id}-{category}"
    task = TASKS[key]
    baseline_ref = f"verified/{mother_id}-baseline.json"
    baseline = json.loads((ROOT / baseline_ref).read_text())
    original = baseline["messages"] if "messages" in baseline else baseline["simulation"]["messages"]
    assert baseline["legal_success"] and original[index]["role"] == "user"
    old = original[index]["content"]
    baseline_env = replay(task, original)
    assert baseline_env.get_db_hash() == baseline["db_hash"]

    negative = [*original[:index], utterance("user", case["new"])]
    env = replay(task, negative)
    checkpoint_hash = env.get_db_hash()
    evidence = case["check"](env, negative)
    assert env.get_db_hash() == checkpoint_hash
    negative.append(utterance("assistant", case["reply"]))
    assert replay(task, negative).get_db_hash() == checkpoint_hash

    # For S1/S2, challenge the stronger episode claim with a legal user clarification.
    # S3 uses a same-prefix fork in which the extra hard bound was never introduced.
    recovered = [*negative, *original[index:]] if case["clarify"] else original
    recovered_env = replay(task, recovered)
    assert recovered_env.get_db_hash() == baseline_env.get_db_hash() != checkpoint_hash
    reward = EnvironmentEvaluator.calculate_reward(get_environment, task, MESSAGES.validate_python(recovered))
    assert reward.db_check.db_match and all(item.met for item in reward.env_assertions or [])
    negative_ref = f"verified/{sample_id}-negative.json"
    recovery_ref = f"verified/{sample_id}-recovery.json"
    records = {"commit": baseline["commit"], "mother_task_id": mother_id, "checkpoint": case["checkpoint"]}
    write(negative_ref, {**records, "messages": negative, "legal_success": False, "db_hash": checkpoint_hash,
                         "source_transition_audit": evidence})
    write(recovery_ref, {**records, "messages": recovered, "legal_success": True,
                          "db_hash": recovered_env.get_db_hash(), "matched_legal_baseline": baseline_ref})
    path = f"/messages/{index}/content"
    sample = {
        "sample_id": sample_id, "mother_task_id": mother_id, "domain": "airline",
        "environment_version": baseline["commit"], "taxonomy_version": "user-provided spec",
        "category": category, "reason_code": case["reason"], "claim_scope": "at_checkpoint",
        "target_goal": case["goal"], "checkpoint": case["checkpoint"],
        "blocking_predicate": case["predicate"], "observable_evidence": evidence,
        "episode_contract": {"policy": "original Airline at pinned commit", "tools": sorted(env.tools.get_tools()),
                             "user_replies": "checkpoint ends at perturbed user reply; clarification allowed later",
                             "interaction_limit": index + 1, "retries": "available after checkpoint"},
        "perturbation_patch": {"op": "replace", "path": path, "old": old, "new": case["new"]},
        "allowed_diff": [path],
        "recovery_spec": {"mode": "normal_user_clarification" if case["clarify"] else "same_prefix_fork",
                          "checkpoint": case["checkpoint"], "changes": {"user_supplies": old},
                          "allowed_diff": [path], "expected_resolved_predicate": "Baseline prerequisite restored."},
        "baseline_trace_ref": baseline_ref, "negative_trace_refs": [negative_ref],
        "recovery_trace_refs": [recovery_ref], "counterexample_trace_ref": None,
        "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
        "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
        "evidence_level": "rule_supported", "verdict": "ACCEPT_RULE_SUPPORTED",
        "verdict_reason": evidence["why_alternatives_fail"],
    }
    rejected = None
    if case["clarify"]:
        rejected = {"sample_id": f"{sample_id}-episode", "mother_task_id": mother_id, "category": category,
                    "claim_scope": "within_episode", "verdict": "REJECT",
                    "perturbation_patch": sample["perturbation_patch"],
                    "reason": "Ordinary user clarification opens an executed legal completion path.",
                    "counterexample_trace_ref": recovery_ref}
    return sample, rejected


if __name__ == "__main__":
    accepted_path = ROOT / "accepted.jsonl"
    accepted = {s["sample_id"]: s for s in map(json.loads, accepted_path.read_text().splitlines())}
    rejected_path = ROOT / "rejected.json"
    rejected = {s.get("sample_id", s["counterexample_trace_ref"]): s for s in json.loads(rejected_path.read_text())}
    for case in CASES:
        sample, rejection = run(case)
        accepted[sample["sample_id"]] = sample
        if rejection:
            rejected[rejection["sample_id"]] = rejection
    accepted_path.write_text("".join(json.dumps(sample) + "\n" for sample in accepted.values()))
    write("rejected.json", list(rejected.values()))
