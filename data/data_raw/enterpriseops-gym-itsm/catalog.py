"""Build the pinned Oracle ITSM inventory and public score audit."""

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

import pyarrow.parquet as parquet


COMMIT = "271f2c357f763376997dfd16807fcde2474ae41b"
ORACLE = "c8e538eae8a6205294f0a86675fefdc1fac408f6"
IMAGE = "shivakrishnareddyma225/enterpriseops-gym-mcp-itsm@sha256:a234ae3fb7cee196ba25e6b9957969dea829919b6e8271dddae128f065aaf39f"
SOURCES = {
    "oracle": ("ServiceNow-AI/EnterpriseOps-Gym", ORACLE, "oracle/itsm-00000-of-00001.parquet",
               "63240f60ee8810e50267034137b811f4c06c5f2cd84fcd8b1122448e871f9f4b"),
    "results": ("Brendan/openhands_ce_data_enterprise_ops", "da606f2e8ab40ead4447e67d2f749f4f0099c480",
                "data/test-00000-of-00001.parquet", "2d48abc7aa439d70ce49eb7c42401769252f526acc6ce8de2ffae9ca6a0ec6c4"),
    "dev": ("Brendan/openhands_ce_data_dev", "8f99eef9a2ed6f99907622cfc58747109789af1f",
            "data/valid-00000-of-00001.parquet", "61b0c7323da1f73883c8461f28db94b2fe54f32649c79f86d65a4ba6e8d7cf99"),
}
RANDY = "task_20251223_132605_091_764e5ead_dd00cc8f"


def read_pinned(path, source):
    if hashlib.sha256(path.read_bytes()).hexdigest() != SOURCES[source][3]:
        raise ValueError(f"Unexpected {source} Parquet digest")
    return parquet.read_table(path).to_pylist()


def canonical(row):
    return {key: json.loads(value) if key in {"gym_servers_config", "verifiers"} else value
            for key, value in row.items()}


def full_score(row, score):
    checks = score.get("verification_results") or {}
    return (row["resolved"] is True and score.get("resolved") is True
            and len(checks) == score["total_verifiers"] == score["passed_verifiers"] > 0
            and all(check.get("passed") is True for check in checks.values()))


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    for source in SOURCES:
        parser.add_argument(source, type=Path)
    parser.add_argument("--seed-archive", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    output = args.output
    tasks = {}
    for row in read_pinned(args.oracle, "oracle"):
        task = canonical(row)
        if task["domain"] != "itsm" or tasks.setdefault(task["task_id"], task) != task:
            raise ValueError("Unexpected Oracle domain or conflicting duplicate task")
    seed_paths = sorted({config["seed_database_file"] for task in tasks.values()
                         for config in task["gym_servers_config"]})
    seeds = []
    if args.seed_archive:
        blob = args.seed_archive.read_bytes()
        git_sha = hashlib.sha1(f"blob {len(blob)}\0".encode() + blob).hexdigest()
        if git_sha != "f6475dae9f47769ad67dca72705d9a0719c7c0cd":
            raise ValueError("Seed archive does not match the fixed source Git blob")
        (output / "seeds").mkdir(parents=True, exist_ok=True)
        with ZipFile(args.seed_archive) as archive:
            for name in seed_paths:
                contents = archive.read(name)
                path = output / "seeds" / Path(name).name
                path.write_bytes(contents)
                seeds.append({"path": path.relative_to(output).as_posix(), "source": name,
                              "sha256": hashlib.sha256(contents).hexdigest()})
    counts = {source: Counter() for source in ("results", "dev")}
    public = []
    eligible = Counter()
    for source, tally in counts.items():
        for raw in read_pinned(getattr(args, source), source):
            if raw["domain"] != "itsm":
                continue
            score = json.loads(raw["enterprise_ops_test_result"])
            task_id = raw["task_id"]
            task = tasks.get(task_id)
            differences = ([key for key, value in canonical({key: raw[key] for key in task}).items()
                            if value != task[key]] if task is not None else ["task_id"])
            full = full_score(raw, score)
            tally["records"] += 1
            tally["full_records"] += full
            tally["compatible_full_records"] += full and not differences
            if full and not differences:
                eligible[task_id] += 1
            public.append({"task_id": task_id, "source": source, "model": raw["model"],
                           "all_verifiers_passed": full, "passed_verifiers": score["passed_verifiers"],
                           "total_verifiers": score["total_verifiers"], "differing_fields": differences,
                           "archive_payload_available": False})
    order = sorted(eligible, key=lambda task_id: (task_id != RANDY, len(tasks[task_id]["selected_tools"]), task_id))
    output.mkdir(parents=True, exist_ok=True)
    for filename, records in [("tasks.jsonl", tasks.values()), ("public_trajectory_index.jsonl", public)]:
        with (output / filename).open("w", encoding="utf-8") as target:
            for record in records:
                target.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    dump(output / "scope.json", {"benchmark": "enterpriseops-gym-itsm", "commit": COMMIT, "domain": "itsm",
                                 "variant": "oracle", "task_ids": sorted(tasks), "task_count": len(tasks),
                                 "oracle_tool_union_count": len({tool for task in tasks.values() for tool in task["selected_tools"]}),
                                 "sources": {key: dict(zip(("dataset", "revision", "file", "sha256"), value))
                                             for key, value in SOURCES.items()},
                                 "image": IMAGE, "image_platform": "linux/amd64", "port": 8006,
                                 "seed_paths": seed_paths, "archived_seeds": seeds,
                                 "public_counts": counts, "public_full_compatible_tasks": len(eligible)})
    dump(output / "candidate_review.json", {"mode": "baseline_queue_not_negative_candidates",
                                            "candidates": [{"task_id": task_id, "status": "pending_native_baseline"}
                                                           for task_id in order[:10]]})
    with (output / "coverage.csv").open("w", encoding="utf-8", newline="") as target:
        writer = csv.writer(target, lineterminator="\n")
        writer.writerow(("task_id", "compatible_full_public_records", "first_batch", "native_baseline", "accepted_sample_id"))
        writer.writerows((task_id, eligible[task_id], task_id in order[:10], "not_run", "") for task_id in sorted(tasks))


if __name__ == "__main__":
    main()
