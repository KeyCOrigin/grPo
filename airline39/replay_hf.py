"""Replay Hugging Face Airline traces with consolidated tool response IDs restored."""
import csv
import hashlib
import json
import sys
from pathlib import Path

from tau2.domains.airline.environment import get_environment, get_tasks
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

ROOT = Path(__file__).resolve().parent
REVISION = "07264f1d253a618fc20966670eddc44246212916"


def normalize(row):
    messages = []
    awaiting = []
    for original in row["messages"]:
        message = dict(original)
        message.pop("turn_idx", None)
        role = message["role"]
        if role == "system":
            continue
        if role == "tool":
            if not awaiting:
                raise ValueError("Tool response has no preceding call")
            call = awaiting.pop(0)
            message["id"] = call["id"]
            message["requestor"] = call["requestor"]
        else:
            if awaiting:
                raise ValueError("Missing response before next conversation turn")
            awaiting.extend(message.get("tool_calls") or [])
            content = message.get("content")
            if role == "assistant" and content:
                try:
                    parsed = json.loads(content)
                except (ValueError, TypeError):
                    parsed = None
                if isinstance(parsed, dict) and set(parsed) == {"message"} and isinstance(parsed["message"], str):
                    message["content"] = parsed["message"]
        messages.append(message)
    if awaiting:
        raise ValueError("Missing final tool responses")
    return messages


def main():
    cache = Path(sys.argv[1])
    index_path = Path(sys.argv[2])
    scope = json.loads((ROOT / "scope.json").read_text())
    tasks = {f"airline_{task.id}": task for task in get_tasks(None)}
    audit = {key: [] for key in scope["task_ids"]}
    archive = {}
    suffix = "_priority" if "--priority" in sys.argv else ""
    output = ROOT / f"hf_baseline_candidates{suffix}"
    output.mkdir(exist_ok=True)
    index = json.loads(index_path.read_text())
    assert index["sha"] == REVISION
    old_path = ROOT / f"hf_replay_audit{suffix}.json"
    old = json.loads(old_path.read_text()) if old_path.exists() else {}
    cached = {
        (r["file"], r["line"]): r for entries in old.get("tasks", {}).values() for r in entries
    } if old.get("revision") == REVISION else {}
    for entry in index["siblings"]:
        name = entry["rfilename"]
        if not name.endswith(".jsonl"):
            continue
        path = cache / name
        if not path.is_file():
            continue
        assert path.stat().st_size == entry["size"], name
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if entry.get("lfs"):
            assert digest == entry["lfs"]["sha256"], name
        archive[name] = digest
        with path.open() as stream:
            for line, text in enumerate(stream, 1):
                row = json.loads(text)
                key = row["meta"]["id"]
                if str(key).isdigit():
                    key = f"airline_{key}"
                if row["task_name"] != "airline" or key not in audit:
                    continue
                score = row["eval_result"]["score"]
                if "--priority" in sys.argv and key not in {"airline_23", "airline_32", "airline_39"}:
                    continue
                result = {"file": name, "line": line, "archived_score": score}
                previous = cached.get((name, line))
                if (previous is not None and old["archive_sha256"].get(name) == digest
                        and previous["result"] != "REPLAY_ERROR"
                        and (not previous.get("trace") or (ROOT / previous["trace"]).is_file())):
                    audit[key].append(previous)
                    continue
                audit[key].append(result)
                if score != 1 and key not in {"airline_23", "airline_32", "airline_39"}:
                    result["result"] = "NOT_REPLAYED_SCORE_BELOW_ONE"
                    continue
                try:
                    messages = normalize(row)
                    from pydantic import TypeAdapter
                    from tau2.data_model.message import Message

                    typed = TypeAdapter(list[Message]).validate_python(messages)
                    checks = EnvironmentEvaluator.calculate_reward(get_environment, tasks[key], typed)
                    if not checks.db_check.db_match or not all(c.met for c in checks.env_assertions or []):
                        result["result"] = "STATE_MISMATCH"
                        continue
                    result["result"] = "STATE_MATCH"
                    result["protocol_violation_indices"] = [
                        i for i, msg in enumerate(messages)
                        if len(msg.get("tool_calls") or []) > 1
                        or (msg.get("tool_calls") and (msg.get("content") or "").strip())
                    ]
                    file = f"{key}-{path.stem}-{line}.json"
                    (output / file).write_text(json.dumps(
                        {"dataset_revision": REVISION, "source_file": name, "line": line,
                         "commit": scope["commit"], "task_id": key, "messages": messages},
                        ensure_ascii=False, indent=2) + "\n")
                    result["trace"] = f"{output.name}/{file}"
                except (ValueError, AssertionError) as error:
                    result["result"] = "REPLAY_ERROR"
                    result["error"] = str(error)
    if not suffix:
        assert all(len(runs) == len(archive) for runs in audit.values())
    (ROOT / f"hf_replay_audit{suffix}.json").write_text(json.dumps(
        {"revision": REVISION, "archive_sha256": archive, "tasks": audit},
        ensure_ascii=False, indent=2) + "\n")
    with (ROOT / f"hf_coverage{suffix}.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["task_id", "archive_runs", "archive_full_score", "replayed", "state_matches",
                         "protocol_clean_matches", "replay_errors"])
        for key, runs in audit.items():
            writer.writerow([key, len(runs), sum(r["archived_score"] == 1 for r in runs),
                             sum(r["result"] != "NOT_REPLAYED_SCORE_BELOW_ONE" for r in runs),
                             sum(r["result"] == "STATE_MATCH" for r in runs),
                             sum(r["result"] == "STATE_MATCH" and not r["protocol_violation_indices"] for r in runs),
                             sum(r["result"] == "REPLAY_ERROR" for r in runs)])


if __name__ == "__main__":
    main()
