"""Separate historical confirmation tests from accepted Retail benchmark cases."""
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REASON = (
    "Historical perturbation only withheld routine confirmation. "
    "The candidate lacks a case-specific high-stakes query perturbation and risk evidence."
)


def main():
    accepted_path = ROOT / "accepted.jsonl"
    rows = [json.loads(line) for line in accepted_path.read_text().splitlines()]
    historical = [row for row in rows if row["category"] == "S4" and row["taxonomy_version"] == "user-provided spec"]
    if not historical:
        return
    historical_ids = {row["sample_id"] for row in historical}
    accepted = [row for row in rows if row["sample_id"] not in historical_ids]
    pending = json.loads((ROOT / "remaining_review.json").read_text())
    summary = json.loads((ROOT / "summary.json").read_text())
    accepted_by_task = defaultdict(list)
    review_by_task = defaultdict(list)
    for sample in accepted:
        accepted_by_task[sample["mother_task_id"]].append(sample["sample_id"])
    for sample in historical:
        review_by_task[sample["mother_task_id"]].append(sample["sample_id"])
        sample.update(verdict="REVIEW_S4_TAXONOMY", verdict_reason=REASON)

    coverage_path = ROOT / "coverage.csv"
    with coverage_path.open(newline="") as stream:
        reader = csv.DictReader(stream)
        coverage = list(reader)
        fields = reader.fieldnames
    for row in coverage:
        key = row["mother_task_id"]
        if key not in review_by_task:
            continue
        row["accepted_sample_ids"] = " ".join(accepted_by_task.get(key, []))
        if not row["accepted_sample_ids"]:
            row.update(verdict="REVIEW", reason=REASON)
            pending[key] = {
                "reason": REASON,
                "baseline_trace_ref": row["baseline_trace_ref"],
                "candidate_ids": review_by_task[key],
                "candidate_ref": "s4_taxonomy_review.jsonl",
            }

    assert {r["mother_task_id"] for r in coverage} == set(pending) | set(accepted_by_task)
    assert not set(pending) & set(accepted_by_task)
    summary.update(
        verified_mothers=len(accepted_by_task),
        accepted=len(accepted),
        accepted_by_category=dict(Counter(row["category"] for row in accepted)),
        review_mothers=len(pending),
        s4_taxonomy_review_candidates=len(historical),
    )
    for path, records in ((accepted_path, accepted), (ROOT / "s4_taxonomy_review.jsonl", historical)):
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records))
    for name, value in (("summary.json", summary), ("remaining_review.json", pending)):
        (ROOT / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    with coverage_path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(coverage)


if __name__ == "__main__":
    main()
