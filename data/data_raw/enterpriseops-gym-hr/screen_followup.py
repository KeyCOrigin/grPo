"""Run read-only HR preflight against the fixed benchmark image and official seed."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from replay_round2 import Replay


def pick(result, collection, fields):
    return [{field: row.get(field) for field in fields} for row in result[collection]]


def run(task, inputs, database_dir):
    replay = Replay(task, database_dir, "screen", inputs)
    original_checks = replay.verifiers()
    if task["task_id"].endswith("4c081ddc"):
        fields = ("hr_case_id", "number", "hr_service", "assignment_group", "status")
        for case in (49, 58):
            replay.call("list_hr_cases", lambda r: pick(r, "hr_cases", fields), hr_case_id=str(case))
            fields_task = ("hr_case_task_id", "parent_case", "status", "active", "task_type")
            result = replay.call("list_hr_case_tasks", lambda r: pick(r, "hr_case_tasks", fields_task),
                                 parent_case=str(case))
            assert any(t["active"] and t["status"] == "work_in_progress" for t in result["hr_case_tasks"])
        surveys = replay.query(
            "SELECT case_task_id, count(*) FROM survey_instance WHERE case_task_id IN (122,145) "
            "AND answer_1 IS NOT NULL AND answer_2 IS NOT NULL AND answer_3 IS NOT NULL "
            "AND answer_4 IS NOT NULL AND answer_5 IS NOT NULL GROUP BY case_task_id ORDER BY case_task_id"
        )
        assert surveys == [(122, 1), (145, 1)]
        task_columns = [column[1] for column in replay.query("PRAGMA table_info(hr_case_task)")]
        assert not any("mandatory" in column or "required" in column for column in task_columns)
        audit = {"answered_surveys_by_task": surveys, "native_explicit_mandatory_marker": False,
                 "oracle_can_read_survey_answers": False, "status": "review_baseline_semantics"}
    else:
        article = replay.call("retrieve_knowledge_articles",
                              lambda r: pick(r, "knowledge_articles", ("knowledge_id", "title", "state")),
                              title="New Hire Orientation", state="published")
        assert len(article["knowledge_articles"]) == 1
        replay.call("list_user_groups", lambda r: pick(r, "user_groups", ("group_id", "name", "active")),
                    name="HR Service Desk")
        actor, = task["gym_servers_config"]
        who, = replay.query("SELECT role FROM user WHERE user_id=?", (actor["user_info"]["user_id"],))
        memberships = replay.query("SELECT group_id FROM user_group_member WHERE user_id=29 ORDER BY group_id")
        assert who == ("admin",) and memberships == [(7,)]
        assert "must be active and a current member of the specified assignment_group" in task["system_prompt"]
        assert "add_new_group_member" not in replay.tools and "list_group_members" not in replay.tools
        audit = {"actor_role": who[0], "assignee_user_id": 29, "required_group_id": 4,
                 "actual_group_ids": [row[0] for row in memberships], "status": "review_baseline_policy"}
    assert original_checks == replay.verifiers()
    return {"task_id": task["task_id"], "database_id": replay.database_id,
            "seed_sha256": sha256(replay.seed.read_bytes()).hexdigest(),
            "execution_mode": "native_mcp_read_only_preflight_plus_sql_audit",
            "calls": replay.calls, "verification": original_checks, "state_audit": audit}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--database-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    for line in (args.inputs / "hr.jsonl").read_text().splitlines():
        task = json.loads(line)
        record = run(task, args.inputs, args.database_dir)
        path = args.output / f"{task['task_id']}-followup-preflight.json"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
        print(record["task_id"], record["state_audit"]["status"])
