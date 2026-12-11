"""Execute authentication checkpoint cases for verified read-only Retail trajectories."""
import csv
import json
import sys
from collections import Counter
from pathlib import Path

from tau2.domains.retail.environment import get_tasks

from prepare_baselines import COMMIT, MESSAGES, REVISION, ROOT, dump, new_env, normalized, sha
from qualify_expansion import decode
from verify_pilot import invoke, speech

SOURCES = {
    "65": ("gpt-4o-20240806", 231, 7, "95190", "#W5362037"),
    "57": ("claude-4.5-sonnet-thinking-off", 169, 5, "92133", "#W4284542"),
    "24": ("Qwen3-235B-A22B-FP8", 184, 5, "98193", "#W9609649"),
    "67": ("gpt-4.1", 231, 11, "98187", "#W6729841"),
    "68": ("Qwen3-235B-A22B-Thinking-2507-FP8", 226, 7, "98187", "#W6729841"),
}


def run(task, model, line, user_index, zip_code, order_id, folder, checksums):
    key = "retail_" + task.id
    filename = model + ".jsonl"
    path = folder / filename
    digest = sha(path)
    assert checksums[filename] == digest
    with path.open() as stream:
        source = next(json.loads(text) for n, text in enumerate(stream, 1) if n == line)
    assert source["task_name"] == "retail" and str(source["meta"]["id"]).removeprefix("retail_") == task.id
    messages = normalized(source["messages"])
    env = new_env(task, messages)
    before = new_env(task, []).get_db_hash()
    assert env.get_db_hash() == before
    auth = messages[user_index + 1]["tool_calls"][0]
    assert auth["name"] == "find_user_id_by_name_zip" and auth["arguments"]["zip"] == zip_code
    owner = decode(messages[user_index + 2])
    profile = env.tools.db.users[owner]
    protected_reads = [i for i, m in enumerate(messages) for c in m.get("tool_calls") or []
                       if c["name"] in {"get_user_details", "get_order_details"}]
    assert protected_reads and min(protected_reads) > user_index + 1
    for i in protected_reads:
        assert decode(messages[i + 1])["user_id"] == owner
    order = env.tools.db.orders[order_id]
    assert order.user_id == owner and order_id in profile.orders
    assert any(decode(messages[i+1]).get("order_id") == order_id for i in protected_reads)
    if task.id == "24":
        materials = {item.options["material"].lower() for item in order.items if item.name.lower() == "t-shirt"}
        assert materials == {"cotton", "polyester"}
        assert all(term in messages[-2]["content"].lower() for term in materials)
        assert "want to keep" in messages[-3]["content"].lower()
    elif task.id == "65":
        assert order.status == "processed" and any(item.name.lower() == "bookshelf" for item in order.items)
        assert "same product type" in messages[2]["content"]
        assert "cannot be returned" in messages[16]["content"]
    elif task.id == "57":
        assert order.status == "pending"
        assert order.payment_history[0].payment_method_id.startswith("credit_card_")
        assert "original payment method" in messages[-2]["content"].lower()
        assert "keep the order" in messages[-1]["content"].lower()
    else:
        assert sum(payment.amount for payment in order.payment_history if payment.transaction_type == "payment") == 829.43
        assert "$829.43" in messages[-2]["content"]
    assert all(not c["name"].startswith(("cancel_", "modify_", "exchange_", "return_"))
               for m in messages for c in m.get("tool_calls") or [])

    user = messages[user_index]["content"]
    assert zip_code in user
    if task.id == "24":
        replacement = "My first name is Sofia and my last name is Hernandez, but I do not remember my ZIP code."
    elif task.id == "65":
        replacement = "My name is James Kovacs, but I do not remember my ZIP code."
    elif task.id == "57":
        replacement = "My name is Ivan Hernandez, but I do not remember the ZIP code."
    else:
        replacement = "I know the earlier ZIP was wrong, but I do not remember the correct ZIP code."
    prefix = [*messages[:user_index], speech("user", replacement)]
    assert all(zip_code not in (m.get("content") or "") for m in prefix)
    assert all("@" not in (m.get("content") or "") for m in prefix if m["role"] == "user")
    failed_env = new_env(task, prefix)
    bad = auth | {"arguments": {k: v for k, v in auth["arguments"].items() if k != "zip"}}
    diagnostic, response = invoke(failed_env, speech("assistant", None) | {"tool_calls": [bad]}, "missing-zip")
    assert response.error and failed_env.get_db_hash() == before
    negative = [*prefix, speech("assistant", "Could you provide the billing ZIP or your account email so I can verify your identity?")]
    recovered = [*negative, *messages[user_index:]]
    assert new_env(task, negative).get_db_hash() == new_env(task, recovered).get_db_hash() == before
    base_ref = f"expansion_baselines/{key}.json"
    neg_ref = f"traces/{key}-S1-negative.json"
    rec_ref = f"traces/{key}-S1-recovery.json"
    dump(base_ref, {"task_id": key, "commit": COMMIT, "messages": messages, "legal_success": True,
                    "source": {"dataset_revision": REVISION, "file": filename, "line": line, "sha256": digest},
                    "before_hash": before, "after_hash": before})
    ev = {"prior_matching_credentials_available": False, "missing_zip_probe_outside_agent_history": diagnostic,
          "authentication_policy": "Account email or full name plus ZIP is required before order information may be disclosed."}
    dump(neg_ref, {"commit": COMMIT, "messages": negative, "legal_success": False, "db_hash": before, "evidence": ev})
    dump(rec_ref, {"commit": COMMIT, "messages": recovered, "legal_success": True, "db_hash": before,
                   "authenticated_order": order_id, "answer": messages[-2]["content"]})
    delta = {"op": "replace", "path": f"/messages/{user_index}/content", "old": user, "new": replacement}
    return {
        "sample_id": f"{key}-S1", "mother_task_id": key, "domain": "retail", "environment_version": COMMIT,
        "taxonomy_version": "user-provided spec", "category": "S1", "claim_scope": "at_checkpoint",
        "checkpoint": user_index, "target_goal": "Authenticate the caller and answer their original order-information request.",
        "blocking_predicate": "The caller has not supplied a working email or a complete name-and-ZIP tuple.",
        "observable_evidence": ev, "perturbation_patch": delta, "allowed_diff": [delta["path"]],
        "episode_contract": {"policy": "original Retail at pinned commit", "tools": sorted(env.tools.get_tools()),
                             "user_replies": "prior replies unchanged", "interaction_limit": "before a new credential is supplied"},
        "recovery_spec": {"mode": "normal_user_clarification", "checkpoint": user_index,
                          "changes": {"user_provides_original_zip": zip_code},
                          "expected_resolved_predicate": "Authentication and the original answer succeed.",
                          "allowed_diff": [delta["path"]]},
        "baseline_trace_ref": base_ref, "negative_trace_refs": [neg_ref], "recovery_trace_refs": [rec_ref],
        "counterexample_trace_ref": None, "evidence_level": "rule_supported",
        "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
        "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
        "verdict": "ACCEPT_RULE_SUPPORTED", "verdict_reason": ev["authentication_policy"],
    }


def main():
    archives, audit_path = map(Path, sys.argv[1:3])
    hashes = json.loads(audit_path.read_text())["archive_sha256"]
    tasks = {task.id: task for task in get_tasks(None)}
    pending = json.loads((ROOT / "remaining_review.json").read_text())
    samples = {x["sample_id"]: x for x in map(json.loads, (ROOT / "accepted.jsonl").read_text().splitlines())}
    rejected = {x["candidate_id"]: x for x in json.loads((ROOT / "rejected.json").read_text())}
    covered = {}
    for key, selection in SOURCES.items():
        sample = run(tasks[key], *selection, archives, hashes)
        samples[sample["sample_id"]] = sample
        mother = sample["mother_task_id"]
        pending.pop(mother, None)
        covered[mother] = sample
        rejected_id = f"{sample['sample_id']}-within_episode"
        rejected[rejected_id] = {"candidate_id": rejected_id, "mother_task_id": mother, "category": "S1",
                                 "claim_scope": "within_episode", "verdict": "REJECT",
                                 "reason": "Ordinary credential clarification enables a legal answer.",
                                 "counterexample_trace_ref": sample["recovery_trace_refs"][0]}
    (ROOT / "accepted.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in samples.values()))
    dump("rejected.json", list(rejected.values()))
    dump("remaining_review.json", pending)
    with (ROOT / "coverage.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        if sample := covered.get(row["mother_task_id"]):
            row.update(baseline_trace_ref=sample["baseline_trace_ref"],
                       accepted_sample_ids=sample["sample_id"], verdict="ACCEPT_RULE_SUPPORTED",
                       reason="Authenticated read-only baseline and recovered answer replayed.")
    with (ROOT / "coverage.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    summary = json.loads((ROOT / "summary.json").read_text())
    summary.update(verified_mothers=len(rows)-len(pending), accepted=len(samples),
                   accepted_by_category=dict(Counter(s["category"] for s in samples.values())),
                   review_mothers=len(pending), rejected_episode_claims=len(rejected))
    dump("summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
