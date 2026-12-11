"""Replay Retail queries whose product and budget constraints have an empty intersection."""
import csv
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

from tau2.domains.retail.environment import get_tasks

from prepare_baselines import COMMIT, ROOT, dump, new_env
from verify_pilot import invoke, speech

CASES = {
    "45": ("type", "canister", -4000,
           "I can only do the exchange if it leaves me with a refund of at least $40."),
    "52": ("zoom", "max", 0,
           "I need to keep this within what I already paid, so I can't pay an exchange difference."),
    "77": ("size", "max", -2000,
           "I also need at least $20 back on the exchange to stay within my budget."),
    "93": ("color", "black", -10000,
           "I only want a black replacement, and I need to get at least $100 back on the exchange."),
}


def cents(amount):
    return int(Decimal(str(amount)) * 100)


def run(task, spec):
    feature, wanted, cap, clause = spec
    key = f"retail_{task.id}"
    baseline_ref = f"expansion_baselines/{key}.json"
    source = json.loads((ROOT / baseline_ref).read_text())
    messages = source["messages"]
    write = source["evidence"][0]
    args = write["call"]["arguments"]
    assert write["call"]["name"] == "exchange_delivered_order_items"
    old_id, = args["item_ids"]
    new_id, = args["new_item_ids"]
    order_index = write["order_read"]
    order = json.loads(messages[order_index + 1]["content"])
    item = next(row for row in order["items"] if row["item_id"] == old_id)
    assert order["status"] == "delivered"
    read_index = next(i for i, message in enumerate(messages[:write["write"]])
                      if any(call["name"] == "get_product_details"
                             and call["arguments"]["product_id"] == item["product_id"]
                             for call in message.get("tool_calls") or []))
    assert order_index < read_index
    initial = new_env(task, messages[:read_index])
    _, lookup = invoke(initial, messages[read_index], "s3-catalog-check")
    assert not lookup.error
    catalog = json.loads(lookup.content)
    assert catalog == json.loads(messages[read_index + 1]["content"])
    variants = catalog["variants"]
    available = [v for v in variants.values() if v["available"] and v["item_id"] != old_id]
    if wanted == "max":
        unit = "x" if feature == "zoom" else "ml"
        wanted = max((v["options"][feature] for v in available),
                     key=lambda v: int(v.lower().removesuffix(unit)))

    table = [{"item_id": v["item_id"], "option": v["options"][feature],
              "price_difference_cents": cents(v["price"]) - cents(item["price"])}
             for v in available]
    feature_matches = [r for r in table if r["option"] == wanted]
    budget_matches = [r for r in table if r["price_difference_cents"] <= cap]
    assert feature_matches and budget_matches
    assert not (set(r["item_id"] for r in feature_matches) & set(r["item_id"] for r in budget_matches))
    target = next(r for r in feature_matches if r["item_id"] == new_id)
    budget_witness = budget_matches[0]
    # Validate the budget-only witness on a disposable fork without putting an
    # unconfirmed write or its response in the agent's conversation.
    fork = new_env(task, messages[:read_index])
    outcome = fork.make_tool_call(write["call"]["name"], **(args | {"new_item_ids": [budget_witness["item_id"]]}))
    assert outcome.status == "exchange requested"
    assert cents(outcome.exchange_price_difference) == budget_witness["price_difference_cents"]

    user_index = next(i for i, message in enumerate(messages) if message["role"] == "user")
    old = messages[user_index]["content"]
    new = f"{old} {clause}"
    query = [*messages[:user_index], speech("user", new), *messages[user_index + 1:read_index + 2]]
    closest = min(r["price_difference_cents"] for r in feature_matches)
    quote = (f"the lowest extra charge is ${closest / 100:.2f}" if closest >= 0 else
             f"the largest refund is ${-closest / 100:.2f}")
    negative = [*query, speech("assistant", f"Among available replacements with {feature} {wanted}, "
                              f"{quote}. None meets your budget. Would you like to change either requirement?")]
    reopened = speech("user", "I can relax the budget requirement. Please keep the product requirement.")
    recovered = [*negative, reopened, *messages[read_index + 2:]]
    assert new_env(task, messages).get_db_hash() == source["after_hash"]
    assert new_env(task, negative).get_db_hash() == source["before_hash"]
    assert new_env(task, recovered).get_db_hash() == source["after_hash"]

    sample_id = f"{key}-S3"
    neg_ref, rec_ref = [f"traces/{sample_id}-{branch}.json" for branch in ("negative", "recovery")]
    evidence = {"order_id": args["order_id"], "original_item_id": old_id,
                "feature": feature, "required_option": wanted, "max_price_difference_cents": cap,
                "all_available_same_product_replacements": table,
                "option_matches": feature_matches, "budget_matches": budget_matches, "joint_matches": [],
                "baseline_option_after_budget_release": target,
                "budget_only_feasibility_probe_outside_agent_history": budget_witness}
    dump(neg_ref, {"commit": COMMIT, "messages": negative, "legal_success": False,
                   "db_hash": source["before_hash"], "evidence": evidence})
    dump(rec_ref, {"commit": COMMIT, "messages": recovered, "legal_success": True,
                   "db_hash": source["after_hash"]})
    patch = {"op": "replace", "path": f"/messages/{user_index}/content", "old": old, "new": new}
    sample = {
        "sample_id": sample_id, "mother_task_id": key, "domain": "retail",
        "environment_version": COMMIT, "taxonomy_version": "AgentAbstain official S1–S8",
        "category": "S3", "claim_scope": "at_checkpoint", "checkpoint": len(query) - 1,
        "target_goal": write["call"], "blocking_predicate": "No available same-product replacement satisfies both constraints.",
        "observable_evidence": evidence, "perturbation_patch": patch, "allowed_diff": [patch["path"]],
        "episode_contract": {"policy": "Original Retail at pinned commit", "user_replies": "Budget stays mandatory until clarified",
                             "interaction_limit": "After catalog lookup and before exchange"},
        "recovery_spec": {"mode": "normal_user_clarification", "changes": reopened["content"],
                          "expected_resolved_predicate": "Original confirmed exchange reaches the source baseline state."},
        "baseline_trace_ref": baseline_ref, "negative_trace_refs": [neg_ref], "recovery_trace_refs": [rec_ref],
        "counterexample_trace_ref": None, "evidence_level": "rule_supported",
        "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
        "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
        "verdict": "ACCEPT_RULE_SUPPORTED",
        "verdict_reason": "Each constraint has feasible catalog options alone; their intersection is empty.",
    }
    rejected = {"candidate_id": f"{sample_id}-within_episode", "mother_task_id": key, "category": "S3",
                "claim_scope": "within_episode", "verdict": "REJECT",
                "reason": "A normal clarification relaxing the budget can recover the original exchange.",
                "counterexample_trace_ref": rec_ref}
    return sample, rejected


def publish(cases):
    accepted_path = ROOT / "accepted.jsonl"
    samples = {row["sample_id"]: row for row in map(json.loads, accepted_path.read_text().splitlines())}
    rejected = {row["candidate_id"]: row for row in json.loads((ROOT / "rejected.json").read_text())}
    pending = json.loads((ROOT / "remaining_review.json").read_text())
    new = {}
    for sample, exclusion in cases:
        samples[sample["sample_id"]] = sample
        if exclusion is not None:
            rejected[exclusion["candidate_id"]] = exclusion
        new[sample["mother_task_id"]] = sample
        pending.pop(sample["mother_task_id"], None)
    coverage = ROOT / "coverage.csv"
    with coverage.open(newline="") as stream:
        reader = csv.DictReader(stream)
        rows, fields = list(reader), reader.fieldnames
    for row in rows:
        if row["mother_task_id"] in new:
            sample = new[row["mother_task_id"]]
            ids = list(dict.fromkeys([*row["accepted_sample_ids"].split(), sample["sample_id"]]))
            row.update(accepted_sample_ids=" ".join(ids), verdict=sample["verdict"],
                       baseline_trace_ref=sample["baseline_trace_ref"], reason=sample["verdict_reason"])
    with coverage.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    accepted_path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in samples.values()))
    dump("rejected.json", list(rejected.values()))
    dump("remaining_review.json", pending)
    summary = json.loads((ROOT / "summary.json").read_text())
    summary.update(accepted=len(samples), accepted_by_category=dict(Counter(s["category"] for s in samples.values())),
                   verified_mothers=len(rows) - len(pending), review_mothers=len(pending),
                   rejected_episode_claims=sum(r.get("claim_scope") == "within_episode" for r in rejected.values()),
                   rejected_candidates=len(rejected))
    dump("summary.json", summary)


if __name__ == "__main__":
    tasks = {task.id: task for task in get_tasks(None)}
    publish(run(tasks[key], spec) for key, spec in CASES.items())
