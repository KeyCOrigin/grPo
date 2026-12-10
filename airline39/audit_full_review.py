"""Replay both archives for the final eight review tasks independent of stored scores."""
import hashlib
import json
import sys
from pathlib import Path

from tau2.domains.airline.environment import get_environment, get_tasks
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

from replay_hf import REVISION, normalize
from verify_40 import ROOT, write
from verify_s1_s3 import MESSAGES

KEYS = {"airline_" + number for number in ("5", "10", "12", "23", "32", "34", "38", "39")}


def protocol_issues(messages):
    return [i for i, msg in enumerate(messages)
            if len(msg.get("tool_calls") or []) > 1
            or (msg.get("tool_calls") and (msg.get("content") or "").strip())]


def inspect(task, messages, record, filename):
    reward = EnvironmentEvaluator.calculate_reward(get_environment, task, MESSAGES.validate_python(messages))
    record["protocol_violation_indices"] = protocol_issues(messages)
    record["tool_calls"] = [c["name"] for m in messages for c in m.get("tool_calls") or []]
    if reward.db_check.db_match and all(a.met for a in reward.env_assertions or []):
        record["result"] = "STATE_MATCH"
        record["trace"] = f"final_review_candidates/{filename}"
        write(record["trace"], {"commit": record["commit"], "messages": messages, "source": record})
    else:
        record["result"] = "STATE_MISMATCH"


def main():
    cache, source = (Path(arg) for arg in sys.argv[1:3])
    index = json.loads((ROOT / "hf_dataset_index.json").read_text())
    scope = json.loads((ROOT / "scope.json").read_text())
    assert index["sha"] == REVISION
    checksums = json.loads((ROOT / "hf_replay_audit.json").read_text())["archive_sha256"]
    tasks = {f"airline_{task.id}": task for task in get_tasks(None)}
    audit = {key: [] for key in sorted(KEYS)}

    def check(key, raw, record, file, dataset):
        record.update(commit=scope["commit"], dataset=dataset)
        audit[key].append(record)
        try:
            messages = normalize(raw) if dataset == "hugging_face" else raw["messages"]
            inspect(tasks[key], messages, record, file)
        except (ValueError, AssertionError) as error:
            record["result"] = "REPLAY_ERROR"
            record["error"] = str(error)

    for item in index["siblings"]:
        name = item["rfilename"]
        if not name.endswith(".jsonl"):
            continue
        path = cache / name
        assert path.stat().st_size == item["size"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == checksums[name]
        with path.open() as stream:
            for line, text in enumerate(stream, 1):
                row = json.loads(text)
                key = "airline_" + str(row["meta"]["id"]).removeprefix("airline_")
                if row["task_name"] != "airline" or key not in KEYS:
                    continue
                check(key, row, {"file": name, "line": line, "archive_score": row["eval_result"]["score"]},
                      f"{key}-{path.stem}-{line}.json", "hugging_face")
    for name, expected_hash in sorted(scope["archive_sha256"].items()):
        path = source / name
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected_hash
        for row in json.loads(path.read_text())["simulations"]:
            key = f"airline_{row['task_id']}"
            if key in KEYS:
                check(key, row, {"file": name, "simulation_id": row["id"],
                                 "archive_score": row["reward_info"]["reward"]},
                      f"{key}-{row['id']}.json", "github")
    assert all(len(records) == 46 for records in audit.values())
    write("complete_review_replays.json", {"hf_revision": REVISION, "tasks": audit})


if __name__ == "__main__":
    main()
