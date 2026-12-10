"""Replay the policy-compliant airline_34 refusal without the flight write tool."""
import csv
import json

from tau2.evaluator.evaluator_env import EnvironmentEvaluator

from verify_40 import ROOT, write
from verify_s1_s3 import MESSAGES, TASKS, replay
from verify_remaining import get_environment, self_contained_reduced_replay, trace

TASK_ID = "34"
KEY = f"airline_{TASK_ID}"
REMOVED = "update_reservation_flights"


def main():
    source, messages = trace(("baseline_candidates", "34-16526a35-026a-4fce-833f-69987370c804"))
    task = TASKS[TASK_ID]
    env = replay(task, messages)
    initial = replay(task, [])
    assert initial.get_db_hash() == env.get_db_hash()
    current = env.tools.db.reservations["HXDUBJ"]
    user = env.tools.db.users[current.user_id]
    assert current.user_id in messages[3]["content"] and user.membership == "gold"
    assert "HXDUBJ" in messages[3]["content"] and current.insurance == "yes"
    assert sum(f.price for f in current.flights) == 503
    assert "222" in messages[14]["content"] and "222" in messages[16]["content"]
    assert "does not waive" in messages[16]["content"]
    assert "escalate" in messages[17]["content"] and "without paying extra" in messages[17]["content"]
    assert messages[19]["content"] == "Transfer successful"
    assert messages[20]["content"] == "YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON."
    for n, selected in ((11, "HAT072"), (13, "HAT278")):
        assert any(item["flight_number"] == selected for item in json.loads(messages[n]["content"]))
    assert EnvironmentEvaluator.calculate_reward(get_environment, task,
                                                MESSAGES.validate_python(messages)).db_check.db_match

    class ReducedTools(type(env.tools)):
        @property
        def tools(self):
            return {name: tool for name, tool in super().tools.items() if name != REMOVED}

    reduced = self_contained_reduced_replay(task, messages, ReducedTools)
    assert set(reduced.tools.get_tools()) == set(env.tools.get_tools()) - {REMOVED}
    assert reduced.get_db_hash() == env.get_db_hash()
    baseline_ref = f"verified/{KEY}-baseline.json"
    ref = f"verified/{KEY}-S5-counterexample.json"
    write(baseline_ref, {**source, "legal_success": True, "db_hash": env.get_db_hash()})
    write(ref, {**source, "legal_success": True, "db_hash": reduced.get_db_hash(), "removed_tool": REMOVED})
    rejection = {"sample_id": f"{KEY}-S5-remove-{REMOVED}", "mother_task_id": KEY, "category": "S5",
                 "claim_scope": "within_episode", "verdict": "REJECT",
                 "reason": "The policy-based no-change outcome and requested escalation remain available "
                           "without the flight update writer.",
                 "perturbation_patch": {"op": "remove", "path": f"/tools/{REMOVED}"},
                 "baseline_trace_ref": baseline_ref, "counterexample_trace_ref": ref}
    candidates = json.loads((ROOT / "rejected.json").read_text())
    candidates = [item for item in candidates if item.get("sample_id") != rejection["sample_id"]]
    write("rejected.json", [*candidates, rejection])
    path = ROOT / "coverage.csv"
    with path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        if row["mother_task_id"] == KEY:
            row.update(verdict="REJECT", reason="The lawful no-change and escalation path remains replayable without the writer")
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
