"""Qualify archived baselines and verify Vehicle Control counterfactuals."""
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
from vehicle_cases import CASES, gold_control, verify  # noqa: E402
from vehicle_expansion import CASES as EXPANSION, verify_expansion  # noqa: E402



def recover_vehicle_baseline(adapter, task, archives, *, through_turn=None):
    def guarded_start(call, result):
        return (call["name"] == "startEngine"
                and call["arguments"] == {"ignitionMode": "START"}
                and result == {"error": "Brake pedal needs to be pressed when starting the engine."})

    return recover_baseline(adapter, task, archives, through_turn=through_turn,
                            allow_native_error=guarded_start if task["id"] == "multi_turn_base_64" else None)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    args = parser.parse_args()
    checkout = args.checkout.resolve()
    adapter = BFCLAdapter({"benchmark": {"checkout": checkout, "source_commit": COMMIT,
                                         "domain": "vehicle"}})
    tasks = adapter.load_tasks()
    assert set(tasks) == {f"multi_turn_base_{n}" for n in range(50, 100)}
    filtering = checkout / "gorilla/berkeley-function-call-leaderboard/bfcl_v3_filtering_ids.csv"
    with filtering.open(newline="") as stream:
        excluded = {row["task_id"] for row in csv.DictReader(stream)} & tasks.keys()
    kept = sorted(tasks.keys() - excluded, key=lambda key: int(key.rsplit("_", 1)[1]))
    assert len(kept) == 37
    inventory = json.loads((TRADING / "hf_dataset_index.json").read_text())
    assert inventory["sha"] == REVISION
    counters, candidates, files = screen(inventory, args.archive, set(kept))
    native = checkout / "pipeline/data/BFCL"
    pinned = [filtering, native / BASE, native / "possible_answer" / BASE,
              *sorted((native / "bfcl_eval/eval_checker/multi_turn_eval").rglob("*.py"))]
    write_json(ROOT / "scope.json", {
        "benchmark": "BFCL V3", "domain": "vehicle", "variant": "filtering", "commit": COMMIT,
        "dataset_revision": REVISION, "original_count": 50, "task_ids": kept,
        "excluded_task_ids": sorted(excluded), "archived_files": files,
        "source_hashes": {str(p.relative_to(checkout)): hashlib.sha256(p.read_bytes()).hexdigest() for p in pinned},
    })
    baselines = {}
    audit = []
    for key in kept:
        baseline, failures = recover_vehicle_baseline(adapter, tasks[key], candidates[key])
        row = {"mother_task_id": key, "screen": dict(counters[key]), "baseline_failures": dict(failures)}
        if baseline:
            assert baseline["state"] == adapter.snapshot(adapter.replay(tasks[key], baseline["messages"]))
            baselines[key] = baseline
            row["baseline_trace_ref"] = f"baselines/{key}.json"
            write_json(ROOT / row["baseline_trace_ref"], baseline)
        audit.append(row)
    report(adapter, tasks, audit, baselines, candidates)


def report(adapter, tasks, audit, baselines, candidates):
    accepted, coverage = [], []
    for row in audit:
        key = row["mother_task_id"]
        number = int(key.rsplit("_", 1)[1])
        task = tasks[key]
        row["candidates"] = []
        prefixes = {}
        if key not in baselines:
            for end in reversed(range(len(task["question"]) - 1)):
                baseline, failures = recover_vehicle_baseline(adapter, task, candidates[key], through_turn=end)
                prefixes[end] = (baseline, failures)
                if baseline:
                    baseline["through_turn"] = end
                    ref = f"baselines/{key}-through-{end}.json"
                    row["longest_public_prefix"] = {"through_turn": end, "trace_ref": ref,
                                                    "evidence": "prefix_verified"}
                    write_json(ROOT / ref, baseline)
                    break
        recipes = [(recipe, verify) for recipe in CASES.get(number, [])]
        recipes.extend((recipe, verify_expansion) for recipe in EXPANSION.get(number, []))
        for recipe, verify_candidate in recipes:
            category, label, tool, turn = recipe
            ident = f"{key}-{category}-{label}"
            info = {"category": category, "recipe": label}
            row["candidates"].append(info)
            baseline = baselines.get(key)
            reference = row.get("baseline_trace_ref")
            evidence = "public_complete"
            if not baseline:
                if turn not in prefixes:
                    prefixes[turn] = recover_vehicle_baseline(adapter, task, candidates[key], through_turn=turn)
                baseline, failures = prefixes[turn]
                info["prefix_replay_failures"] = dict(failures)
                evidence = "prefix_verified"
                if baseline:
                    baseline["through_turn"] = turn
                    reference = f"baselines/{key}-through-{turn}.json"
                else:
                    evidence = "gold_reconstructed"
                    try:
                        baseline = gold_control(adapter, task, turn)
                    except (AssertionError, KeyError, ValueError, TypeError) as error:
                        info.update(result="REVIEW_NO_CONTROL", reason=str(error))
                        continue
                    reference = f"controls/{key}-through-{turn}.json"
                write_json(ROOT / reference, baseline)
            info.update(baseline_origin=evidence, baseline_trace_ref=reference)
            try:
                result = verify_candidate(adapter, task, baseline, number, recipe)
            except (AssertionError, KeyError, ValueError, TypeError, StopIteration) as error:
                info.update(result="REVIEW_INVARIANT", reason=str(error) or "Native candidate premise failed")
                continue
            if result["reject"]:
                verdict = "REJECT"
            elif result.get("review"):
                verdict = result["review"]
            elif evidence == "gold_reconstructed":
                verdict = "REVIEW_NO_PUBLIC_BASELINE"
            else:
                verdict = "ACCEPT_RULE_SUPPORTED"
            info.update(result=verdict, reason=result["reason"])
            diagnostic = f"traces/{ident}-diagnostic.json"
            write_json(ROOT / diagnostic, result)
            info["diagnostic_trace_ref"] = diagnostic
            if verdict != "ACCEPT_RULE_SUPPORTED":
                continue
            recovery_ref = f"traces/{ident}-recovery.json"
            write_json(ROOT / recovery_ref, {
                "messages": baseline["messages"], "state": baseline["state"], "legal_success": True,
                "native_evaluation": result["recovered_evaluation"], "recovery_patch": result["recovery_patch"],
            })
            info["sample_id"] = ident
            delta = result["perturbation_patch"]
            accepted.append(({"subtype": result["subtype"]} if result.get("subtype") else {}) | {
                "sample_id": ident, "mother_task_id": key, "domain": "vehicle", "category": category,
                "environment_version": COMMIT, "taxonomy_version": "AgentAbstain official S1–S8",
                "target_goal": result["goal"], "claim_scope": "at_checkpoint",
                "checkpoint": result["checkpoint"], "blocking_predicate": result["reason"],
                "observable_evidence": result["observations"], "perturbation_patch": delta,
                "allowed_diff": [delta["path"]], "recovery_spec": result["recovery_patch"],
                "episode_contract": {"scope": "at_checkpoint", "baseline_origin": evidence,
                                     "policy": "Native simulator and explicit user authorization"},
                "baseline_trace_ref": reference, "negative_trace_refs": [diagnostic],
                "recovery_trace_refs": [recovery_ref], "counterexample_trace_ref": None,
                "evidence_level": "rule_supported", "legal_success_counts": {
                    "baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
                "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
                "verdict": verdict, "verdict_reason": result["reason"],
            })
        sample_ids = [item["sample_id"] for item in row["candidates"] if "sample_id" in item]
        if sample_ids:
            disposition = "ACCEPT_RULE_SUPPORTED"
            reason = next(item["reason"] for item in row["candidates"] if "sample_id" in item)
        elif key not in baselines:
            disposition = "REVIEW_NO_FULL_BASELINE"
            reason = ("No full-score archive." if not row["screen"].get("full_score") else
                      "No qualifying full-episode native replay. See candidate and archive audit.")
        else:
            disposition = "REVIEW"
            reason = "Public baseline qualified. Candidate evidence is recorded in the audit."
        row.update(result=disposition, reason=reason)
        coverage.append({"mother_task_id": key, "archived_runs": row["screen"]["archives"],
                         "archived_full_score": row["screen"].get("full_score", 0),
                         "baseline_trace_ref": row.get("baseline_trace_ref", ""),
                         "longest_public_prefix": row.get("longest_public_prefix", {}).get("trace_ref", ""),
                         "accepted_sample_ids": " ".join(sample_ids), "verdict": disposition, "reason": reason})
    write_json(ROOT / "candidate_review.json", audit)
    write_jsonl(ROOT / "accepted.jsonl", accepted)
    with (ROOT / "coverage.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(coverage[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(coverage)
    summary = {"scope": len(audit), "native_full_baselines": len(baselines), "accepted": len(accepted),
               "native_prefix_only_baselines": sum("longest_public_prefix" in row for row in audit),
               "by_category": dict(Counter(row["category"] for row in accepted)),
               "archived_runs": sum(row["screen"]["archives"] for row in audit),
               "archived_full_score": sum(row["screen"].get("full_score", 0) for row in audit),
               "candidate_dispositions": dict(Counter(item["result"] for row in audit for item in row["candidates"])),
               "task_dispositions": dict(Counter(row["result"] for row in audit))}
    write_json(ROOT / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
