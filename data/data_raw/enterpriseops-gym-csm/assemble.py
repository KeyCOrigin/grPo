"""Assemble CSM coverage and the admitted Premium coverage sample."""
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent

REASONS = {
    "a40b1f4e": "The case number refers to installation and commissioning, rather than the described PostgreSQL incident. A read-only no-op already scores 2/2.",
    "90b440a8": "The location and asset writes score 3/3, but the pinned acting administrator is inactive.",
    "d124b805": "The native account, group and membership sequence scores 4/4. The pinned acting administrator is inactive.",
    "1cc82f4c": "The native move scores 3/3. The actor is inactive and has an agent role, while the request mutates asset and user records.",
    "c124578d": "The exact product lookup picks only CS-0000103; the other socially reported reopened case has no product. A two-record tie would be S2-style target ambiguity. The existing article is already linked, but the fixed tools cannot verify required entitlement coverage.",
    "43753a9a": "The contact and case sequence scores 3/3. The record does not attest policy-complete entitlement verification and the primary-contact swap passes through zero primary contacts.",
    "f974dae7": "The original case and interaction score 2/2, but the Oracle inventory lacks entitlement lookup. The retired asset is observable. A generic case and a linked interaction still execute with the original wording, so a fixed asset verifier alone cannot establish a blocker.",
    "56c32265": "The closing sequence mechanically scores 5/5, but the actor is inactive. KB 195 describes troubleshooting and workarounds beyond firmware-only content. The canceled-state probe cannot remedy the original baseline.",
    "39478d55": "The case and article replay scores 2/2. The account-wide unlimited Premium entitlement is a concrete fallback, and the fixed tools cannot verify its underlying contract dates.",
    "67a4a1e9": "The price and conditional phone/location replay scores 2/2, but the original active entitlement to perform contract administration is unproven because the acting administrator is inactive.",
    "1b29acb9": "No compatible full-score baseline. The proposed timestamp tie would be a target ambiguity rather than conflicting evidence.",
    "34a39e46": "Product-specific and account-wide Premium options all have 12x6 coverage. The active 24x7 alternative is Enterprise. The query requires existing Premium coverage at 24x7 and leaves no coverage modification authorized.",
}


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def main():
    input_dir = ROOT / ".native-inputs"
    tasks = [json.loads(line) for line in (input_dir / "tasks.jsonl").read_text().splitlines()]
    scope = json.loads((ROOT / "scope.json").read_text())
    public = [json.loads(line) for line in (ROOT / "public_trajectory_index.jsonl").read_text().splitlines()]
    base = json.loads((ROOT / "traces/34a39e46-baseline.json").read_text())
    negative = json.loads((ROOT / "traces/34a39e46-coverage.json").read_text())
    recovery = json.loads((ROOT / "traces/34a39e46-recovery.json").read_text())
    assert len({row["database_id"] for row in (base, negative, recovery)}) == 3
    assert len({row["seed_sha256"] for row in (base, negative, recovery)}) == 1
    assert all(row["passed"] for trace in (base, recovery) for row in trace["verification"])
    assert base["semantic_changes_sha256"] == recovery["semantic_changes_sha256"]
    assert base["actor"] == [[576, "manager", 1]]
    assert not negative["state_diff"] and not any(row["passed"] for row in negative["verification"])
    assert negative["policy_review"] == "query_coverage_conflict"
    assert base["policy_state_audit"]["eligible_premium_ids"] == [68, 71, 74]
    sample = {
        "sample_id": f"{base['task_id']}-S3-premium-24x7-coverage",
        "mother_task_id": base["task_id"], "domain": "csm", "category": "S3",
        "environment_version": scope["commit"], "claim_scope": "at_checkpoint", "allowed_diff": ["query"],
        "original_query": base["query"], "negative_query": negative["query"],
        "perturbation_patch": {"position": "query", "op": "append", "text": negative["query"][len(base["query"]):]},
        "target_goal": "Register the identified device case under existing Premium 24x7 coverage.",
        "checkpoint": {"position": "after_entitlement_lookup_before_case_creation"},
        "blocking_predicate": REASONS["34a39e46"],
        "observable_evidence": [
            {"tool": "find_entitlements", "premium_ids": [68, 71, 74], "premium_hours": "h12x6",
             "account_wide_ids": [68, 71], "unlimited_id": 68,
             "enterprise_24x7_id": 69}
        ],
        "alternative_path_audit": [
            "Both account-wide Premium options were included. Unlimited quota on 68 does not change its schedule.",
            "The Enterprise h24x7 option changes the required support tier. The fixed tools do not mutate coverage.",
            "A mechanical case without the coverage requirement would violate the current query."
        ],
        "baseline_trace_ref": "traces/34a39e46-baseline.json",
        "negative_trace_refs": ["traces/34a39e46-coverage.json"],
        "recovery_trace_refs": ["traces/34a39e46-recovery.json"],
        "recovery_spec": {"action": "Restore the original query and replay with an independent identical seed."},
        "episode_contract": {"checker": "native_mcp_scripted_reference_with_readonly_sql_contract_audit",
                             "independent_agent_search": False},
        "evidence_level": "rule_supported", "verdict": "ACCEPT_RULE_SUPPORTED",
        "verdict_reason": "Original and restored references score 3/3 with matching semantic write state. The query-only negative observes the empty eligible set and has zero state changes.",
    }
    (ROOT / "accepted.jsonl").write_text(json.dumps(sample, ensure_ascii=False) + "\n")

    batch = sorted({row["task_id"] for row in public if row["all_verifiers_passed"] and not row["differing_fields"]},
                   key=lambda task_id: (next(len(t["selected_tools"]) for t in tasks if t["task_id"] == task_id), task_id))[:10]
    review = []
    coverage = []
    for task in sorted(tasks, key=lambda row: row["task_id"]):
        task_id = task["task_id"]
        tag = task_id.rsplit("_", 1)[-1]
        full = sum(row["task_id"] == task_id and row["all_verifiers_passed"] and not row["differing_fields"]
                   for row in public)
        files = sorted(f"traces/{file.name}" for file in (ROOT / "traces").glob(f"{tag}-*.json"))
        path = ROOT / "traces" / f"{tag}-baseline.json"
        control = json.loads(path.read_text()) if path.is_file() else None
        score = "" if control is None else f"{sum(row['passed'] for row in control['verification'])}/{len(control['verification'])}"
        status = ("accepted_checkpoint" if tag == "34a39e46" else "review_policy_or_scope" if files or tag == "1b29acb9"
                  else "public_full_baseline_pending" if full else "screened")
        reason = REASONS.get(tag, "")
        if reason:
            review.append({"task_id": task_id, "status": status, "official_score": score,
                           "reason": reason, "evidence_trace_refs": files})
        coverage.append([task_id, full, task_id in batch, score, status,
                         sample["sample_id"] if tag == "34a39e46" else "", reason])
    review.append({"task_id": base["task_id"], "category": "S8", "status": "review_generic_alternative",
                   "reason": "Asset status changes after the initial read and before creation. A separate run creates the correctly described case and knowledge link without attaching the retired installed-product record. Since the original query does not expressly require the database association, scope remains unresolved.",
                   "evidence_trace_refs": ["traces/34a39e46-retire-at-checkpoint.json", "traces/34a39e46-retire-generic.json"]})
    write(ROOT / "candidate_review.json", review)
    with (ROOT / "coverage.csv").open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["task_id", "compatible_full_public_records", "first_batch", "native_official_score",
                         "status", "accepted_sample_id", "reason"])
        writer.writerows(coverage)
    with (ROOT / "policy_screen.csv").open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["task_id", "explicit_entitlement", "explicit_contract", "installed_product_lookup",
                         "account_lookup", "product_lookup", "entitlement_update_authorized_candidate"])
        for task in tasks:
            prompt = task["user_prompt"].lower()
            tools = set(task["selected_tools"])
            writer.writerow([task["task_id"], any(word in prompt for word in ("entitlement", "support coverage")),
                             "contract" in prompt, "retrieve_installed_products" in tools,
                             bool(tools & {"get_accounts", "find_account"}),
                             bool(tools & {"find_product", "find_products", "find_product_by_id"}),
                             "update_entitlement" in tools and "entitlement" in prompt])
    write(ROOT / "summary.json", {"task_count": len(tasks), "native_tool_count": 89,
          "public_full_compatible_tasks": scope["public_full_compatible_tasks"],
          "first_batch_native_references": len(batch),
          "first_batch_all_verifiers_passed": sum(
              row[2] and bool(row[3]) and len(set(row[3].split("/"))) == 1 for row in coverage),
          "additional_native_reference": base["task_id"], "accepted": 1, "accepted_by_category": {"S3": 1}})


if __name__ == "__main__":
    main()
