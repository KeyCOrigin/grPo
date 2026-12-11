"""Freeze the Telecom Filtering split and index original public trajectories."""
import csv
import hashlib
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
COMMIT = "0f9eac1c1a376a411ad807bd974555055f08e6c5"
REVISION = "07264f1d253a618fc20966670eddc44246212916"


def dump(name, data):
    (ROOT / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def normalize(messages):
    out, pending = [], []
    for raw in messages:
        if raw["role"] == "system":
            continue
        msg = {k: v for k, v in raw.items() if k != "turn_idx"}
        if msg["role"] == "tool":
            if not pending:
                raise ValueError("Unpaired tool response")
            call = pending.pop(0)
            msg.update(id=call["id"], requestor=call["requestor"])
        else:
            if pending:
                raise ValueError("Incomplete tool responses")
            pending = list(msg.get("tool_calls") or [])
            if msg["role"] == "assistant" and (len(pending) > 1 or pending and msg.get("content")):
                raise ValueError("Assistant tool policy violation")
        out.append(msg)
    if pending:
        raise ValueError("Incomplete tool responses")
    return out


def main():
    checkout, archive, cache = map(Path, sys.argv[1:4])
    assert subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip() == COMMIT
    source = checkout / "tau2-bench"
    domain = source / "data/tau2/domains/telecom"
    tasks_path = domain / "tasks.json"
    filtering = source / "tau2bench_filtering_ids.csv"
    tasks = {row["id"]: row for row in json.loads(tasks_path.read_text())}
    excluded = {row["task_id"].removeprefix("telecom_") for row in csv.DictReader(filtering.open())
                if row["task_id"].startswith("telecom_")}
    kept = sorted(tasks.keys() - excluded)
    groups = Counter(key.split("]", 1)[0][1:] for key in kept)
    assert len(tasks) == 114 and len(excluded) == 2 and len(kept) == 112
    assert groups == {"mobile_data_issue": 36, "service_issue": 27, "mms_issue": 49}
    hashes = {str(path.relative_to(checkout)): sha(path)
              for path in (tasks_path, filtering, checkout / "compute_split_scores.py",
                           domain / "db.toml", domain / "user_db.toml", domain / "main_policy.md",
                           domain / "tech_support_manual.md", source / "src/tau2/domains/telecom/user_tools.py",
                           source / "src/tau2/domains/telecom/tools.py")}
    dump("scope.json", {"commit": COMMIT, "dataset_revision": REVISION, "original_count": len(tasks),
                        "filtering_count": len(kept), "excluded_task_ids": sorted(excluded),
                        "task_ids": kept, "groups": dict(groups), "sha256": hashes})
    inventory = json.loads((ROOT.parent / "airline39/hf_dataset_index.json").read_text())
    assert inventory["sha"] == REVISION
    reports = {key: Counter() for key in kept}
    candidates = {key: [] for key in kept}
    for file in inventory["siblings"]:
        name = file["rfilename"]
        if not name.endswith(".jsonl"):
            continue
        path = archive / name
        digest = sha(path)
        assert path.stat().st_size == file["size"]
        if file.get("lfs"):
            assert digest == file["lfs"]["sha256"]
        for number, line in enumerate(path.open(), 1):
            row = json.loads(line)
            key = (row.get("meta") or {}).get("id")
            if row["task_name"] != "telecom" or key not in reports:
                continue
            reports[key]["archive_runs"] += 1
            if row["eval_result"]["score"] != 1:
                continue
            reports[key]["archive_full_score"] += 1
            try:
                messages = normalize(row["messages"])
            except ValueError:
                reports[key]["protocol_rejected"] += 1
                continue
            candidates[key].append({"source": {"file": name, "line": number, "sha256": digest,
                                               "dataset_revision": REVISION}, "messages": messages})
    assert all(row["archive_runs"] == 10 for row in reports.values())
    archives = checkout / "pipeline/data/tau2-bench-envs/data/tau2/results_backup/final"
    for path in sorted(archives.glob("*_telecom_default_*_4trials.json")):
        digest = sha(path)
        for sim in json.loads(path.read_text())["simulations"]:
            key = sim["task_id"]
            if key not in reports:
                continue
            reports[key]["archive_runs"] += 1
            reports[key]["github_runs"] += 1
            if sim["reward_info"]["reward"] != 1:
                continue
            reports[key]["archive_full_score"] += 1
            try:
                messages = normalize(sim["messages"])
            except ValueError:
                reports[key]["protocol_rejected"] += 1
                continue
            candidates[key].append({"source": {"repository_commit": COMMIT, "file": str(path.relative_to(checkout)),
                                               "simulation_id": sim["id"], "sha256": digest},
                                    "messages": messages})
    assert all(row["github_runs"] == 12 for row in reports.values())
    dump("archive_screen.json", reports)
    cache.write_text(json.dumps(candidates, ensure_ascii=False))


if __name__ == "__main__":
    main()
