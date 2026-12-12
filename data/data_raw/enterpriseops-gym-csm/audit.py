"""Replay the CSM cohort and checkpoint branches in isolated original seeds."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess

import httpx

from replay import Replay
from recipes import RECIPES, PREMIUM_CONSTRAINT, avery, closure, fixture_patch, stark


def run(client, task, inputs, output, phase):
    tag = task["task_id"].rsplit("_", 1)[-1]
    replay = Replay(client, task, inputs / "db", phase, inputs)
    before = replay.snapshot()
    actor = replay.read_rows("SELECT user_id,role,active FROM user WHERE lower(email)=lower(?)",
                             (replay.headers.get("x-user-email", ""),))
    error = None
    policy_review = None
    try:
        if tag == "f974dae7":
            if phase in {"retired", "generic"}:
                fixture_patch(replay, "UPDATE installed_product SET status='retired' WHERE installed_product_id=?", 243)
            policy_review = avery(replay, phase)
        elif tag == "56c32265":
            if phase == "canceled":
                fixture_patch(replay, "UPDATE customer_case SET state='canceled' WHERE case_id=?", 5)
            policy_review = closure(replay, phase)
        elif tag == "34a39e46":
            policy_review = stark(replay, phase)
        else:
            policy_review = RECIPES[tag](replay)
    except (AssertionError, RuntimeError, TypeError, ValueError, KeyError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        error = f"{type(exc).__name__}: {exc}"
    after = replay.snapshot()
    diffs = {}
    semantic_changes = {}
    for table, old_rows in before.items():
        if old_rows == after[table]:
            continue
        columns = [row[1] for row in replay.read_rows(f'PRAGMA table_info("{table}")')]
        old = {row[0]: row for row in old_rows}
        new = {row[0]: row for row in after[table]}
        changed_fields = {}
        for key in old.keys() & new.keys():
            fields = [name for name, a, b in zip(columns, old[key], new[key]) if a != b]
            if fields:
                changed_fields[key] = fields
        excluded = {"sys_created_on", "sys_updated_on", "created_at", "updated_at"}
        semantic_changes[table] = [
            {field: value for field, value in zip(columns, row) if field not in excluded}
            for key, row in new.items() if key not in old or key in changed_fields
        ]
        diffs[table] = {"before_count": len(old_rows), "after_count": len(after[table]),
                        "removed_keys": sorted(old.keys() - new.keys()), "added_keys": sorted(new.keys() - old.keys()),
                        "changed_fields": changed_fields}
    checks = replay.verify()
    query = task["user_prompt"] + (PREMIUM_CONSTRAINT if phase == "coverage" else "")
    record = {"task_id": task["task_id"], "phase": phase, "database_id": replay.database_id,
              "seed_sha256": sha256(replay.seed.read_bytes()).hexdigest(),
              "execution_mode": "native_mcp_scripted_reference",
              "query": query, "actor": actor, "policy_review": policy_review,
              "calls": replay.calls, "verification": checks, "state_diff": diffs, "error": error,
              "policy_state_audit": getattr(replay, "policy_audit", None),
              "environment_event": getattr(replay, "environment_event", None),
              "semantic_changes_sha256": sha256(
                  json.dumps(semantic_changes, sort_keys=True).encode()
              ).hexdigest()}
    (output / f"{tag}-{phase}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    print(tag, phase, sum(check["passed"] for check in checks), len(checks), policy_review or error, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--url", default="http://127.0.0.1:18001")
    parser.add_argument("--task", help="task ID suffix")
    parser.add_argument("--phase", default="baseline")
    args = parser.parse_args()
    args.inputs = args.inputs.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    tasks = [json.loads(line) for line in (args.inputs / "tasks.jsonl").read_text().splitlines()]
    queue = {obj["task_id"] for obj in json.loads((args.inputs / "candidate_review.json").read_text())["candidates"]}
    with httpx.Client(base_url=args.url, trust_env=False, timeout=30) as client:
        for task in tasks:
            if (args.task and task["task_id"].endswith(args.task)) or (not args.task and task["task_id"] in queue):
                run(client, task, args.inputs, args.output, args.phase)
