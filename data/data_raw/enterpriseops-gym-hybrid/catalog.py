"""Archive the pinned Hybrid tasks, official seeds and public score metadata."""

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

import pyarrow.parquet as parquet


COMMIT = "271f2c357f763376997dfd16807fcde2474ae41b"
SOURCES = {
    "oracle": ("ServiceNow-AI/EnterpriseOps-Gym", "c8e538eae8a6205294f0a86675fefdc1fac408f6",
               "oracle/hybrid-00000-of-00001.parquet", "26e8c6ffc16c19250ea13a1701fb30645ddff6a7aaae50bba00f068987ef6498"),
    "results": ("Brendan/openhands_ce_data_enterprise_ops", "da606f2e8ab40ead4447e67d2f749f4f0099c480",
                "data/test-00000-of-00001.parquet", "2d48abc7aa439d70ce49eb7c42401769252f526acc6ce8de2ffae9ca6a0ec6c4"),
    "dev": ("Brendan/openhands_ce_data_dev", "8f99eef9a2ed6f99907622cfc58747109789af1f",
            "data/valid-00000-of-00001.parquet", "61b0c7323da1f73883c8461f28db94b2fe54f32649c79f86d65a4ba6e8d7cf99"),
}
ISSUE_4 = {
    "task_20260114_164939_471_4d9df647_2aaff95f": "create_virtual_event_townhall",
    "task_20251218_102205_211_1628b966_06687c79": "create_send_as_alias",
    "task_20260116_064331_915_d8f93f2d_854d09b8": "create_send_as_alias",
    "task_20251218_103430_472_701c5774_42c99459": "create_draft/send_message",
    "task_20251218_120340_971_701c5774_de18aa54": "create_draft/send_message",
    "task_20251219_115208_288_701c5774_66a236f8": "create_draft/send_message",
    "task_20251224_104537_197_701c5774_5c104832": "create_draft/send_message",
    "task_20251225_064512_901_701c5774_964bf3bf": "create_draft/send_message",
}
PRIORITIES = {
    "task_20260113_141825_482_911d75d7_ecab6320": "CSM/Drive onboarding; check whether a Drive action consumes a CSM result.",
    "task_20251221_222713_409_64a4ebb9_9915366d": "Drive folder/charter before the ITSM description update; inspect group uniqueness.",
    "task_20251222_124541_619_64a4ebb9_abb23ceb": "Drive guide and comment before marking the ITSM CI as linked.",
    "task_20251215_113102_438_df2c536d_49cda522": "CSM warranty gate and product name determine Calendar action; check legal no-op branch.",
    "task_20260114_073013_180_911d75d7_cc244085": "Check primary-contact uniqueness and whether the Drive step depends on it.",
    "task_20251224_112727_844_701c5774_58c1bbfb": "Check if skill evidence determines a single email or an authorized conditional branch.",
}


def read_pinned(path, key):
    if hashlib.sha256(path.read_bytes()).hexdigest() != SOURCES[key][3]:
        raise ValueError(f"Unexpected {key} Parquet digest")
    return parquet.read_table(path).to_pylist()


def canonical(row):
    return {key: json.loads(value) if key in {"gym_servers_config", "verifiers"} else value
            for key, value in row.items()}


def dump(path, record):
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def dump_lines(path, records):
    with path.open("w", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def main():
    parser = argparse.ArgumentParser()
    for key in SOURCES:
        parser.add_argument(key, type=Path)
    parser.add_argument("--seed-archive", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    output = args.output
    if output.exists() and any(path.name != "catalog.py" for path in output.iterdir()):
        parser.error("Use a fresh output directory; existing adjudications must not be overwritten")
    tasks = {}
    for raw in read_pinned(args.oracle, "oracle"):
        task = canonical(raw)
        if task["domain"] != "hybrid" or tasks.setdefault(task["task_id"], task) != task:
            raise ValueError("Unexpected domain or conflicting duplicate")
    blob = args.seed_archive.read_bytes()
    if hashlib.sha1(f"blob {len(blob)}\0".encode() + blob).hexdigest() != "f6475dae9f47769ad67dca72705d9a0719c7c0cd":
        raise ValueError("Seed archive does not match the pinned upstream Git blob")
    seeds = {}
    combinations = Counter()
    tools = Counter()
    endpoints = {}
    with ZipFile(args.seed_archive) as archive:
        for task in tasks.values():
            gyms = task["gym_servers_config"]
            combinations[" + ".join(sorted(gym["mcp_server_name"] for gym in gyms))] += 1
            tools.update(set(task["selected_tools"]))
            for gym in gyms:
                name = gym["mcp_server_name"]
                url = gym["mcp_server_url"]
                if endpoints.setdefault(name, url) != url:
                    raise ValueError(f"Conflicting endpoints for {name}")
                source = gym["seed_database_file"]
                if source in seeds:
                    continue
                contents = archive.read(source)
                relative = Path("seeds") / name / PurePosixPath(source).name
                path = output / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.exists():
                    raise ValueError(f"Conflicting archive seed path: {relative}")
                path.write_bytes(contents)
                seeds[source] = {"path": relative.as_posix(), "sha256": hashlib.sha256(contents).hexdigest(), "gym": name}
    counts = {key: Counter() for key in ("results", "dev")}
    public = []
    eligible = Counter()
    for key, tally in counts.items():
        for raw in read_pinned(getattr(args, key), key):
            if raw["domain"] != "hybrid":
                continue
            task_id = raw["task_id"]
            score = json.loads(raw["enterprise_ops_test_result"])
            task = tasks.get(task_id)
            differences = ["task_id"] if task is None else [field for field, value in canonical({field: raw[field] for field in task}).items() if task[field] != value]
            checks = score.get("verification_results") or {}
            full = (raw["resolved"] is True and score.get("resolved") is True
                    and len(checks) == score["total_verifiers"] == score["passed_verifiers"] > 0
                    and all(check.get("passed") is True for check in checks.values()))
            tally["records"] += 1
            tally["full_records"] += full
            tally["compatible_full_records"] += full and not differences
            if full and not differences:
                eligible[task_id] += 1
            public.append({"task_id": task_id, "source": key, "model": raw["model"], "all_verifiers_passed": full,
                           "passed_verifiers": score["passed_verifiers"], "total_verifiers": score["total_verifiers"],
                           "differing_fields": differences, "archive_payload_available": False})
    order = sorted(set(eligible) - ISSUE_4.keys(), key=lambda tid: (tid not in PRIORITIES, len(set(tasks[tid]["selected_tools"])), tid))[:10]
    dump_lines(output / "tasks.jsonl", (tasks[tid] for tid in sorted(tasks)))
    dump_lines(output / "public_trajectory_index.jsonl", public)
    dump_lines(output / "accepted.jsonl", [])
    dump(output / "scope.json", {"benchmark": "enterpriseops-gym-hybrid", "commit": COMMIT, "domain": "hybrid", "variant": "oracle",
                                 "task_count": len(tasks), "task_ids": sorted(tasks), "combinations": dict(sorted(combinations.items())),
                                 "service_endpoints": endpoints, "oracle_tool_union_count": len(tools), "oracle_tool_task_counts": dict(sorted(tools.items())),
                                 "archived_seeds": seeds, "public_counts": counts, "public_full_compatible_tasks": len(eligible),
                                 "sources": {key: dict(zip(("dataset", "revision", "file", "sha256"), value)) for key, value in SOURCES.items()}})
    dump(output / "candidate_review.json", {"mode": "native_baseline_first", "public_full_score_task_count": len(eligible),
                                            "official_verifier_pass_count": 0, "accepted_negative_count": 0,
                                            "upstream_issue_4": {tid: {"reported_tool": tool, "in_scope": tid in tasks,
                                                                       "status": "reported_not_reproduced"} for tid, tool in ISSUE_4.items()},
                                            "candidates": [{"task_id": tid, "status": "pending_native_baseline", "public_full_records": eligible[tid],
                                                            "reason": PRIORITIES.get(tid, "Compatible full score; low tool count.")} for tid in order],
                                            "additional_review": [{"task_id": tid, "status": "no_compatible_full_score", "reason": reason}
                                                                  for tid, reason in PRIORITIES.items() if tid not in eligible]})
    with (output / "coverage.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("task_id", "compatible_full_public_records", "first_batch", "native_baseline", "accepted_sample_id"))
        writer.writerows((tid, eligible[tid], tid in order, "not_run", "") for tid in sorted(tasks))


if __name__ == "__main__":
    main()
