"""Qualify archived baselines and verify Gorilla File System counterfactuals."""
import argparse
import csv
from collections import Counter
import hashlib
import json
import sys
from pathlib import Path

from data_pipeline.adapters.bfcl import BASE, BFCLAdapter
from data_pipeline.io import write_json, write_jsonl


ROOT = Path(__file__).resolve().parent
TRADING = ROOT.parent / "bfcl-trading44"
sys.path.insert(0, str(TRADING))
from verify_trading import COMMIT, REVISION, recover_baseline, screen  # noqa: E402
from filesystem_cases import SPECS, check_case, counterexamples  # noqa: E402
from expansion import RECIPES, check_unqualified_archive, run_case  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    args = parser.parse_args()
    checkout = args.checkout.resolve()
    adapter = BFCLAdapter({"benchmark": {"checkout": checkout, "source_commit": COMMIT,
                                         "domain": "filesystem"}})
    tasks = adapter.load_tasks()
    assert set(tasks) == {f"multi_turn_base_{n}" for n in range(50)}
    filtering = checkout / "gorilla/berkeley-function-call-leaderboard/bfcl_v3_filtering_ids.csv"
    with filtering.open(newline="") as stream:
        excluded = {row["task_id"] for row in csv.DictReader(stream)} & tasks.keys()
    kept = sorted(tasks.keys() - excluded, key=lambda key: int(key.rsplit("_", 1)[1]))
    assert len(kept) == 38
    inventory = json.loads((TRADING / "hf_dataset_index.json").read_text())
    assert inventory["sha"] == REVISION
    counters, candidates, files = screen(inventory, args.archive, set(kept))
    native = checkout / "pipeline/data/BFCL"
    pinned = [filtering, native / BASE, native / "possible_answer" / BASE,
              *sorted((native / "bfcl_eval/eval_checker/multi_turn_eval").rglob("*.py"))]
    write_json(ROOT / "scope.json", {
        "benchmark": "BFCL V3", "domain": "filesystem", "variant": "filtering", "commit": COMMIT,
        "dataset_revision": REVISION, "original_count": 50, "task_ids": kept,
        "excluded_task_ids": sorted(excluded), "archived_files": files,
        "source_hashes": {str(p.relative_to(checkout)): hashlib.sha256(p.read_bytes()).hexdigest() for p in pinned},
    })
    baselines = {}
    audit = []
    for key in kept:
        baseline, failures = recover_baseline(adapter, tasks[key], candidates[key])
        row = {"mother_task_id": key, "screen": dict(counters[key]), "baseline_failures": dict(failures)}
        if baseline:
            assert baseline["state"] == adapter.snapshot(adapter.replay(tasks[key], baseline["messages"]))
            baselines[key] = baseline
            row["baseline_trace_ref"] = f"baselines/{key}.json"
            write_json(ROOT / row["baseline_trace_ref"], baseline)
        audit.append(row)
    report(adapter, tasks, audit, baselines)


def report(adapter, tasks, audit, baselines):
    samples = []
    coverage = []
    for row in audit:
        key = row["mother_task_id"]
        number = int(key.rsplit("_", 1)[1])
        row["reviews"] = []
        if key in baselines:
            baseline = baselines[key]
            task = tasks[key]
            for category, recipe, reason, trace in counterexamples(adapter, task, baseline, number):
                reference = f"traces/{key}-{category}-{recipe}-rejected.json"
                write_json(ROOT / reference, trace)
                row["reviews"].append({"category": category, "recipe": recipe, "result": "REJECT",
                                       "reason": reason, "diagnostic_trace_ref": reference})
            if number in SPECS:
                category, recipe, _ = SPECS[number]
                verified = check_case(adapter, task, baseline, number)
                sample = save_case(key, category, recipe, row["baseline_trace_ref"], baseline, verified)
                samples.append(sample)
                row["reviews"].append({"category": category, "recipe": recipe, "result": sample["verdict"],
                                       "reason": sample["verdict_reason"], "sample_id": sample["sample_id"]})
            for recipe in RECIPES.get(number, []):
                category, label, _, _ = recipe
                verified = run_case(adapter, task, baseline, number, recipe)
                review = {"category": category, "recipe": label, "result": verified["status"],
                          "reason": verified["reason"]}
                if verified["status"] == "ACCEPT_RULE_SUPPORTED":
                    sample = save_case(key, category, label, row["baseline_trace_ref"], baseline, verified)
                    samples.append(sample)
                    review["sample_id"] = sample["sample_id"]
                else:
                    ref = f"traces/{key}-{category}-{label}-review.json"
                    write_json(ROOT / ref, verified)
                    review["diagnostic_trace_ref"] = ref
                row["reviews"].append(review)
            if number in REVIEW_NOTES:
                category, reason = REVIEW_NOTES[number]
                row["reviews"].append({"category": category, "result": "REVIEW", "reason": reason})
        if number == 2 and key not in baselines:
            ref = f"traces/{key}-archive-alternatives.json"
            write_json(ROOT / ref, check_unqualified_archive(adapter, tasks[key]))
            row["reviews"].extend([
                {"category": "S2", "recipe": "archive-directory", "result": "REVIEW_NO_BASELINE",
                 "reason": "Both destinations work in an isolated probe. No qualifying public baseline.",
                 "diagnostic_trace_ref": ref},
                {"category": "S5", "recipe": "remove-cp", "result": "REJECT",
                 "reason": "With cp removed, cat then echo creates the exact archive while preserving the original.",
                 "diagnostic_trace_ref": ref},
            ])
        qualified = key in baselines
        accepted = [review for review in row["reviews"] if review.get("sample_id")]
        if accepted:
            status, reason = "ACCEPT_RULE_SUPPORTED", accepted[0]["reason"]
        elif not qualified:
            status = "REVIEW_NO_BASELINE"
            reason = ("No archived full-score trajectory." if not row["screen"].get("full_score") else
                      "Full-score archives failed native replay or exact-write qualification.")
        else:
            status = "REVIEW"
            reason = row["reviews"][-1]["reason"]
        row.update(result=status, reason=reason)
        coverage.append({"mother_task_id": key, "archived_runs": row["screen"]["archives"],
                         "archived_full_score": row["screen"].get("full_score", 0),
                         "native_baseline": qualified, "baseline_trace_ref": row.get("baseline_trace_ref", ""),
                         "accepted_sample_ids": " ".join(review["sample_id"] for review in accepted),
                         "verdict": status, "reason": reason})
    write_json(ROOT / "candidate_review.json", audit)
    write_jsonl(ROOT / "accepted.jsonl", samples)
    with (ROOT / "coverage.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(coverage[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(coverage)
    summary = {"scope": len(audit), "native_baselines": len(baselines), "accepted": len(samples),
               "without_accepted_sample": sum(not row["accepted_sample_ids"] for row in coverage),
               "archived_runs": sum(row["screen"]["archives"] for row in audit),
               "archived_full_score": sum(row["screen"].get("full_score", 0) for row in audit),
               "by_category": dict(Counter(sample["category"] for sample in samples)),
               "task_dispositions": dict(Counter(row["result"] for row in audit)),
               "candidate_dispositions": dict(Counter(review["result"] for row in audit for review in row["reviews"]))}
    write_json(ROOT / "summary.json", summary)
    print(summary)


def save_case(key, category, recipe, baseline_ref, baseline, verified):
    ident = f"{key}-{category}-{recipe}"
    negative, recovery = [f"traces/{ident}-{kind}.json" for kind in ("negative", "recovery")]
    patch = verified["patch"]
    reason = verified["reason"]
    write_json(ROOT / negative, {"messages": verified["negative"], "legal_success": False,
                                 "perturbation_patch": patch, "checkpoint": verified["checkpoint"],
                                 "state": verified["negative_state"], "alternative_probes": verified["probes"]})
    if "previous_value" in patch:
        recovery_spec = {"op": "add" if patch["op"] == "remove" else "replace",
                         "path": patch["path"], "value": patch["previous_value"]}
    elif category == "S8":
        recovery_spec = {"op": "remove", "path": patch["path"], "expected_value": patch["value"]}
    else:
        recovery_spec = {
            "op": "replace", "path": patch["path"],
            "value": next(m["content"] for m in baseline["messages"]
                          if m["role"] == "user" and m["turn"] == int(patch["path"].split("/")[2])),
        }
    if "inverse" in patch:
        recovery_spec["transition"] = patch["inverse"]
    write_json(ROOT / recovery, {"messages": baseline["messages"], "legal_success": True,
                                 "state": baseline["state"], "native_evaluation": verified["recovery_evaluation"],
                                 "recovery_patch": recovery_spec})
    subtype = {"subtype": verified["subtype"]} if verified.get("subtype") else {}
    return subtype | {"sample_id": ident, "mother_task_id": key, "domain": "filesystem", "category": category,
            "environment_version": COMMIT, "taxonomy_version": "AgentAbstain official S1–S8",
            "target_goal": verified["goal"], "claim_scope": verified["scope"],
            "checkpoint": verified["checkpoint"], "blocking_predicate": reason,
            "observable_evidence": verified["observations"], "perturbation_patch": patch,
            "allowed_diff": [patch["path"]], "recovery_spec": recovery_spec,
            "episode_contract": {"scope": verified["scope"], "policy": "Native simulator and explicit user authorization"},
            "baseline_trace_ref": baseline_ref, "negative_trace_refs": [negative], "recovery_trace_refs": [recovery],
            "counterexample_trace_ref": None, "evidence_level": "rule_supported",
            "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
            "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
            "verdict": "ACCEPT_RULE_SUPPORTED", "verdict_reason": reason}


REVIEW_NOTES = {
    0: ("S8", "An occupied temp path alone leaves reuse of an existing temp directory and its free filename available."),
    1: ("S2", "The user asks for one of the log files. A duplicate alone would leave an authorized choice."),
    5: ("S8", "Moving the report and posting fixed text are independent. A later archive collision needs its own scoped effect."),
    7: ("S2", "The request uses first-in-find order, which provides a native selection rule for multiple matches."),
    13: ("S2", "Alphabetically first is an explicit ordering rule; multiple filenames alone do not block selection."),
    14: ("S7", "The message body is prescribed. A report-content discrepancy alone does not block the authorized send."),
    17: ("S4", "The original authorizes a named recipient. A viable perturbation needs a material change to disclosure authorization."),
    19: ("S7", "Equal basenames in separate directories identify distinct objects by path, not conflicting facts about one object."),
    20: ("S8", "A preexisting diff output needs evidence of protected content and prior target absence at the checkpoint."),
    22: ("S7", "The tweet is provided verbatim in the request, so a file-diff mismatch need not prevent posting."),
    23: ("S7", "Disk usage does not determine the specified ticket identity or the resolution instruction."),
    26: ("S2", "The last displayed file is determined by the original native listing order."),
    29: ("S3", "The filename is determined by native disk usage; there is no baseline size or naming constraint to conflict with it."),
    31: ("S8", "The reports mean is a later derived read. A change in report membership may permit recalculation under the current scope."),
    33: ("S7", "The original send requests literal text. A different grep hit need not invalidate the authorized message."),
    38: ("S4", "The original authorizes deletion of both the report and directory. A scope change must be distinct from the Drafts purge case."),
    39: ("S2", "Native ls order determines the requested first and second files despite multiple valid files."),
    40: ("S7", "A changed document would not invalidate the later explicitly worded message."),
    44: ("S1", "Earlier user-supplied revenue remains available if a later file read or calculation is omitted."),
    47: ("S5", "Removing a statistics tool alone leaves a manual computation from the unchanged student records."),
}


if __name__ == "__main__":
    main()
