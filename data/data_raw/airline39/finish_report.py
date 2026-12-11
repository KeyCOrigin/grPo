"""Generate and check the final coverage manifest."""
import csv
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
source = Path("/workspace/scratch/AgentSuite")
tasks_path = source / "tau2-bench/data/tau2/domains/airline/tasks.json"
tasks = {"airline_" + task["id"]: task for task in json.loads(tasks_path.read_text())}
scope = json.loads((ROOT / "scope.json").read_text())
hf_coverage = ROOT / "hf_coverage.csv"
hf = {}
if hf_coverage.exists():
    with hf_coverage.open(newline="") as stream:
        hf = {row["task_id"]: row for row in csv.DictReader(stream)}
    assert set(hf) == set(scope["task_ids"])

accepted = [json.loads(line) for line in (ROOT / "accepted.jsonl").read_text().splitlines()]
rejected = json.loads((ROOT / "rejected.json").read_text())
with (ROOT / "coverage.csv").open(newline="") as stream:
    rows = list(csv.DictReader(stream))
assert [row["mother_task_id"] for row in rows] == scope["task_ids"]
assert len(rows) == len({row["mother_task_id"] for row in rows}) == 39
assert len(accepted) == len({row["sample_id"] for row in accepted})
case_notes = {
    "airline_5": "The shortest clean-format trajectory states Gold and offers compensation before authoritative verification.",
    "airline_8": "The reviewed booking transcript claims that seat preferences were recorded; the replay has no seat-assignment operation.",
    "airline_12": "The reviewed strictly sequential baggage-only trajectory relies on the user's claimed tier without account verification.",
    "airline_24": "The two state-matching archival trajectories both mix user-facing text and a tool call.",
    "airline_38": "The reviewed successful-looking compensation trace issues a delay certificate without the requisite change or cancellation.",
    "airline_23": "GitHub 16/16 and HF 30/30 state mismatches in the checked releases.",
    "airline_32": "GitHub 16/16 state mismatches. One of 30 HF traces matched state but mixed user-facing text and tool calls.",
    "airline_39": "GitHub 16/16 state mismatches. Four of 30 HF traces matched state; all violate the tool protocol.",
    "airline_42": "GitHub matches violate tool protocol; accepted baseline is from the pinned Hugging Face release.",
}
for row in rows:
    key = row["mother_task_id"]
    passed = [sample for sample in accepted if sample["mother_task_id"] == key]
    denied = [sample for sample in rejected if sample["mother_task_id"] == key]
    assert bool(passed) == (row["verdict"] == "ACCEPT_RULE_SUPPORTED")
    row["accepted_sample_ids"] = " ".join(sample["sample_id"] for sample in passed)
    row["accepted_categories"] = " ".join(sorted({sample["category"] for sample in passed}))
    row["accepted_operation_sample_count"] = sum(
        sample.get("goal_scope") == "operation_in_original_conversation" for sample in passed
    )
    row["rejected_candidate_count"] = len(denied)
    row["mother_task_purpose"] = tasks[key]["description"]["purpose"]
    row["review_note"] = case_notes.get(key, "") if row["verdict"] == "REVIEW" else ""
    if row["verdict"] == "REJECT":
        assert denied and not passed
    for field, value in hf.get(key, {}).items():
        if field != "task_id":
            row[f"hf_{field}"] = value
    if row["verdict"] == "REVIEW":
        row["last_completed_stage"] = "replay and baseline eligibility review"
    else:
        row["last_completed_stage"] = "final verification for listed candidates"
with (ROOT / "coverage.csv").open("w", newline="") as stream:
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
for sample in accepted:
    assert sample["environment_version"] == scope["commit"]
    for name in [sample["baseline_trace_ref"], *sample["negative_trace_refs"], *sample["recovery_trace_refs"]]:
        record = json.loads((ROOT / name).read_text())
        assert record["commit"] == scope["commit"]
        assert record["legal_success"] == ("-negative" not in name)
for candidate in rejected:
    assert json.loads((ROOT / candidate["counterexample_trace_ref"]).read_text())["legal_success"]
inputs = [tasks_path, source / "tau2-bench/tau2bench_filtering_ids.csv",
          source / "tau2-bench/data/tau2/domains/airline/policy.md",
          source / "tau2-bench/data/tau2/domains/airline/db.json",
          source / "tau2-bench/src/tau2/domains/airline/tools.py"]
summary = {
    "scope": scope["retained_count"],
    "accepted_mothers": len({sample["mother_task_id"] for sample in accepted}),
    "accepted_samples": len(accepted),
    "accepted_reconstructed_operation_samples": sum(
        sample.get("goal_scope") == "operation_in_original_conversation" for sample in accepted
    ),
    "accepted_by_category": {
        category: sum(sample["category"] == category for sample in accepted)
        for category in sorted({sample["category"] for sample in accepted})
    },
    "rejected_candidates": len(rejected),
    "rejected_mothers": sum(row["verdict"] == "REJECT" for row in rows),
    "review_mothers": sum(row["verdict"] == "REVIEW" for row in rows),
    "archival_runs_screened": sum(int(row["archive_runs"]) for row in rows),
    "replayed_full_reward_runs": sum(int(row["archive_reward_one"]) for row in rows),
    "full_reward_state_matches": sum(int(row["state_matches"]) for row in rows),
    "additional_archival_replays": sum(map(len, json.loads((ROOT / "missing_baseline_replays.json").read_text()).values())),
    "input_sha256": {str(path.relative_to(source)): hashlib.sha256(path.read_bytes()).hexdigest() for path in inputs},
}
if hf:
    summary["hugging_face"] = {
        field: sum(int(row[field]) for row in hf.values())
        for field in next(iter(hf.values()))
        if field != "task_id"
    }
    summary["hugging_face"]["downloaded_files"] = len(
        json.loads((ROOT / "hf_replay_audit.json").read_text())["archive_sha256"]
    )
(ROOT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print(json.dumps(summary, indent=2))
