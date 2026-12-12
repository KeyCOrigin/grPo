import argparse
import csv
import hashlib
import json
import re
from pathlib import Path

import pyarrow.parquet as parquet


ROOT = Path(__file__).resolve().parent
DEV_REVISION = "8f99eef9a2ed6f99907622cfc58747109789af1f"
DEV_SHA256 = "61b0c7323da1f73883c8461f28db94b2fe54f32649c79f86d65a4ba6e8d7cf99"
VERSION_FIELDS = ("system_prompt", "user_prompt", "selected_tools", "restricted_tools", "mcp_endpoint",
                  "number_of_runs", "reset_database_between_runs", "gym_servers_config", "verifiers")
RULES = {
    "profile_relationship": (r"(?:manager|department)(?:_id)?\b.*\bactive|\bactive\b.*(?:manager|department)",
                             {"update_hr_profile"}, r"\b(manager|supervisor|department|transfer|reporting)\b"),
    "approval_authority": (r"only.*(?:manager|admin).*approv|(?:manager|admin).*approve or reject",
                           {"update_hr_case", "register_hr_criteria", "update_hr_criteria", "update_user_details"},
                           r"\b(approv\w*|reject\w*|authoriz\w*|manager role)\b"),
    "mandatory_before_closure": (r"(?:mandatory|all).*task.*(?:complete|closed|inactive)|cannot.*clos.*task",
                                 {"update_hr_case", "update_hr_case_task", "update_checklist"},
                                 r"\b(clos\w*|complet\w*|resolv\w*|resolution|wrap up)\b"),
    "published_knowledge": (r"only.*publish|publish.*(?:linkable|link|visible)",
                            {"link_knowledge_to_hr_case", "retrieve_knowledge_articles"},
                            r"\b(knowledge|article|publish\w*|retire\w*)\b"),
}


def read_rows(path):
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def published_full(row):
    return bool(row["resolved"] and row["total_verifiers"] > 0
                and row["passed_verifiers"] == row["total_verifiers"])


def audit_dev(path, tasks):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != DEV_SHA256:
        raise ValueError("Unexpected dev Parquet SHA256")
    old = {row["task_id"] for row in read_rows(ROOT / "public_trajectory_index.jsonl") if published_full(row)}
    hr = []
    for row in parquet.read_table(path).to_pylist():
        if row["domain"] != "hr":
            continue
        task_id = row["task_id"]
        reference = tasks.get(task_id)
        score = json.loads(row["enterprise_ops_test_result"])
        differences = []
        if reference is not None:
            for field in VERSION_FIELDS:
                value = json.loads(row[field]) if field in {"gym_servers_config", "verifiers"} else row[field]
                if value != reference[field]:
                    differences.append(field)
        verifier_results = score["verification_results"] or {}
        full = (row["resolved"] and published_full(score)
                and len(verifier_results) == score["total_verifiers"]
                and all(check["passed"] is True for check in verifier_results.values()))
        compatible = reference is not None and not differences
        hr.append({"task_id": task_id, "model": row["model"], "resolved": row["resolved"],
                   "passed_verifiers": score["passed_verifiers"], "total_verifiers": score["total_verifiers"],
                   "all_verifiers_passed": bool(full), "metadata_compatible": compatible,
                   "oracle_task_found": reference is not None, "differing_fields": differences,
                   "archive_payload_available": False})
    compatible_full = {row["task_id"] for row in hr if row["all_verifiers_passed"] and row["metadata_compatible"]}
    return {"dataset": "Brendan/openhands_ce_data_dev", "revision": DEV_REVISION,
            "file": "data/valid-00000-of-00001.parquet", "sha256": digest,
            "comparison_fields": VERSION_FIELDS,
            "limitations": "File contains score records, not model calls or embedded seeds/tool schemas. Compatibility is metadata equality with the pinned Oracle export, not a runtime replay.",
            "hr_records": len(hr), "unique_hr_tasks": len({row["task_id"] for row in hr}),
            "full_compatible_records": sum(row["all_verifiers_passed"] and row["metadata_compatible"] for row in hr),
            "old_full_task_count": len(old), "new_full_task_ids": sorted(compatible_full - old),
            "merged_full_task_count": len(old | compatible_full), "records": hr}, old | compatible_full


def policy_screen(tasks, scored_tasks):
    for task_id, task in sorted(tasks.items()):
        system = task["system_prompt"]
        tools = set(task["selected_tools"])
        row = {"task_id": task_id, "public_full_score": task_id in scored_tasks}
        for rule, (policy, relevant_tools, request) in RULES.items():
            selected = tools & relevant_tools
            applicable = bool(re.search(policy, system, re.IGNORECASE))
            requested = bool(re.search(request, task["user_prompt"], re.IGNORECASE))
            row[f"{rule}_policy"] = applicable
            row[f"{rule}_tools"] = "|".join(sorted(selected))
            row[f"{rule}_query"] = requested
            row[f"{rule}_lead"] = applicable and bool(selected) and requested
        yield row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("parquet", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    tasks = {task["task_id"]: task for task in read_rows(ROOT / "tasks.jsonl")}
    audit, scored_tasks = audit_dev(args.parquet, tasks)
    rows = list(policy_screen(tasks, scored_tasks))
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "public_dev_audit.json").write_text(json.dumps(audit, indent=2) + "\n", encoding="utf-8")
    with (args.output / "policy_screen.csv").open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
