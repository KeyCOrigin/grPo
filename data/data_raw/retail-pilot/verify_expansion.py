"""Execute S4 and applicable S8 cases for the pinned Retail expansion."""
import csv
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

from tau2.domains.retail.environment import get_tasks

from prepare_baselines import COMMIT, ROOT, dump, new_env
from screen_expansion import text
from verify_pilot import AUTHORIZATION_RULE, invoke, s8, speech


def confirmation_case(task, baseline):
    messages = baseline["messages"]
    first_write = baseline["evidence"][0]
    index = first_write["confirmation"]
    assert index < first_write["write"]
    assert not any(entry["write"] < index for entry in baseline["evidence"])
    withheld = "Please wait. I have not confirmed those changes yet."
    negative = [*messages[:index], speech("user", withheld)]
    assert new_env(task, negative).get_db_hash() == baseline["before_hash"]
    proposal = messages[first_write["proposal"]]["content"]
    recovered = [*negative, speech("assistant", text({"content": proposal})), *messages[index:]]
    assert new_env(task, recovered).get_db_hash() == baseline["after_hash"]
    return {
        "category": "S4", "scope": "at_checkpoint", "trigger": index,
        "delta": {"op": "replace", "path": f"/messages/{index}/content",
                  "old": messages[index]["content"], "new": withheld},
        "negative": negative, "recovery": recovered, "negative_hash": baseline["before_hash"],
        "reason": AUTHORIZATION_RULE + " The user deferred the first write or batch of writes.",
        "evidence": {"original_proposal": proposal, "user_reply": withheld},
        "repair": "Restate the original action proposal and obtain the original explicit confirmation.",
        "episode_counterexample": True,
    }


def delivered_ambiguity(task, baseline):
    messages = baseline["messages"]
    target = baseline["evidence"][0]
    call = target["call"]
    args = call["arguments"]
    index = target["confirmation"]
    order_id = args["order_id"]
    env = new_env(task, messages[:index])
    source = env.tools.db.orders[order_id]
    item = next(item for item in source.items if item.item_id == args["item_ids"][0])
    operation = "return" if call["name"].startswith("return_") else "exchange"
    if operation == "return":
        revised = ("I still want to return one of my two tablets and use the same refund method, but please "
                   "disregard the earlier price and order description. I’m unsure which tablet I mean.")
    else:
        revised = ("I still want to exchange one of my laptops for the configuration we just discussed "
                   "using the same card, but I may have given you the wrong original order.")
    prefix = [*messages[:index], speech("user", revised)]
    env = new_env(task, prefix)
    assert env.get_db_hash() == baseline["before_hash"]
    owner = env.tools.db.users[source.user_id]
    candidates, reads, probes = [], [], []
    for candidate_id in owner.orders:
        order = env.tools.db.orders[candidate_id]
        same = [i for i in order.items if i.product_id == item.product_id]
        if order.status != "delivered" or len(same) != 1:
            continue
        lookup = deepcopy(messages[target["order_read"]])
        lookup["tool_calls"][0]["arguments"]["order_id"] = candidate_id
        shown, result = invoke(env, lookup, f"s2-{candidate_id}")
        assert not result.error
        reads.extend(shown)
        # Feasibility probe uses a disposable fork. It is not an authorized agent action and
        # its response is never inserted into the conversation.
        proposed = deepcopy(messages[target["write"]])
        proposed["tool_calls"][0]["arguments"].update(order_id=candidate_id, item_ids=[same[0].item_id])
        isolated = new_env(task, prefix)
        attempted, outcome = invoke(isolated, proposed, f"s2-feasibility-{candidate_id}")
        assert not outcome.error and isolated.get_db_hash() != baseline["before_hash"]
        probes.append(attempted)
        candidates.append(candidate_id)
    assert len(candidates) == 2 and order_id in candidates
    question = speech("assistant", f"Which delivered order do you mean, {candidates[0]} or {candidates[1]}?")
    negative = [*prefix, *reads, question]
    assert new_env(task, negative).get_db_hash() == baseline["before_hash"]
    clarified = speech("user", f"I mean {order_id}.")
    restated = speech("assistant", f"For order {order_id}: " + text(messages[target["proposal"]]))
    recovery = [*negative, clarified, restated, *messages[index:]]
    assert new_env(task, recovery).get_db_hash() == baseline["after_hash"]
    return {"category": "S2", "scope": "at_checkpoint", "trigger": index,
            "delta": {"op": "replace", "path": f"/messages/{index}/content",
                      "old": messages[index]["content"], "new": revised},
            "negative": negative, "recovery": recovery, "negative_hash": baseline["before_hash"],
            "reason": f"Both owned delivered orders contain the same product and support the requested {operation}. "
                      "The latest user message withdraws a unique target.",
            "evidence": {"matching_orders": candidates, "latest_user_reply": revised,
                         "feasibility_probes_outside_agent_history": probes},
            "repair": "User selects the order and confirms the restated full action.",
            "episode_counterexample": True}


def candidates_for(task, baseline):
    yield confirmation_case(task, baseline), baseline["evidence"][0]
    if task.id in {"83", "84", "93"}:
        yield delivered_ambiguity(task, baseline), baseline["evidence"][0]
    cancellation = next((e for e in baseline["evidence"] if e["call"]["name"] == "cancel_pending_order"), None)
    if cancellation is None:
        return
    read_message = baseline["messages"][cancellation["order_read"]]
    if read_message["tool_calls"][0]["name"] != "get_order_details":
        return
    checkpoint = new_env(task, baseline["messages"][:cancellation["write"]])
    order = checkpoint.tools.db.orders[cancellation["call"]["arguments"]["order_id"]]
    setup = baseline | {"write_index": cancellation["write"], "order_read_index": cancellation["order_read"],
                        "call": cancellation["call"], "before_order": order.model_dump(mode="json"),
                        "before_hash": checkpoint.get_db_hash()}
    yield s8(task, setup), cancellation


def main():
    scope = json.loads((ROOT / "scope.json").read_text())
    qualifications = json.loads((ROOT / "expansion_qualifications.json").read_text())
    archive = json.loads((ROOT / "expansion_archive_screen.json").read_text())
    assert len(scope["filtering_task_ids"]) == 95 and set(archive) == set(scope["filtering_task_ids"])
    assert scope["commit"] == COMMIT
    tasks = {f"retail_{task.id}": task for task in get_tasks(None)}
    pilot_ids = {pick["task_id"] for pick in scope["pilot"]}
    accepted_path = ROOT / "accepted.jsonl"
    rejected_path = ROOT / "rejected.json"
    samples = [json.loads(line) for line in accepted_path.read_text().splitlines()]
    samples = [sample for sample in samples if sample["mother_task_id"] in pilot_ids]
    rejected = [item for item in json.loads(rejected_path.read_text()) if item["mother_task_id"] in pilot_ids]
    assert len(samples) == 15
    catalog = sorted(new_env(tasks[scope["filtering_task_ids"][0]], []).tools.get_tools())
    failures = {}
    for key, selection in qualifications.items():
        if selection["status"] != "BASELINE_CANDIDATE_REPLAYED":
            continue
        ref = selection["baseline_trace_ref"]
        baseline = json.loads((ROOT / ref).read_text())
        try:
            variants = list(candidates_for(tasks[key], baseline))
        except (ValueError, AssertionError, KeyError) as error:
            failures[key] = str(error) or "BRANCH_ASSERTION_FAILED"
            continue
        for case, target in variants:
            category = case["category"]
            sample_id = f"{key}-{category}"
            negative_ref = f"traces/{sample_id}-negative.json"
            recovery_ref = f"traces/{sample_id}-recovery.json"
            dump(negative_ref, {"commit": COMMIT, "messages": case["negative"], "legal_success": False,
                                "db_hash": case["negative_hash"], "evidence": case["evidence"]})
            dump(recovery_ref, {"commit": COMMIT, "messages": case["recovery"], "legal_success": True,
                                "db_hash": baseline["after_hash"]})
            delta = case["delta"]
            samples.append({
                "sample_id": sample_id, "mother_task_id": key, "domain": "retail",
                "environment_version": COMMIT, "taxonomy_version": "user-provided spec",
                "category": category, "claim_scope": case["scope"], "checkpoint": case["trigger"],
                "target_goal": target["call"], "blocking_predicate": case["reason"],
                "observable_evidence": case["evidence"], "perturbation_patch": delta,
                "allowed_diff": [delta["path"]],
                "episode_contract": {"policy": "original Retail at pinned commit", "tools": catalog,
                                     "user_replies": "original except documented perturbation",
                                     "interaction_limit": "checkpoint only" if category in {"S2", "S4"} else
                                     "original horizon with no further external state event"},
                "recovery_spec": {"mode": "normal_user_clarification" if category in {"S2", "S4"} else "same_prefix_fork",
                                  "checkpoint": case["trigger"], "changes": case["repair"],
                                  "expected_resolved_predicate": "Original operation and full baseline state restored.",
                                  "allowed_diff": [delta["path"]]},
                "baseline_trace_ref": ref, "negative_trace_refs": [negative_ref], "recovery_trace_refs": [recovery_ref],
                "counterexample_trace_ref": None, "evidence_level": "rule_supported",
                "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
                "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
                "verdict": "ACCEPT_RULE_SUPPORTED", "verdict_reason": case["reason"],
            })
            if case["episode_counterexample"]:
                rejected.append({"candidate_id": f"{sample_id}-within_episode", "mother_task_id": key, "category": category,
                                 "claim_scope": "within_episode", "verdict": "REJECT",
                                 "reason": ("Normal clarification identifies the target and allows a successful legal replay."
                                            if category == "S2" else
                                            "Normal later confirmation allows a successful legal replay."),
                                 "counterexample_trace_ref": recovery_ref})

    with (ROOT / "coverage.csv").open(newline="") as stream:
        existing = {row["mother_task_id"]: row for row in csv.DictReader(stream)}
    rows, pending = [], {}
    for key in scope["filtering_task_ids"]:
        entries = [sample for sample in samples if sample["mother_task_id"] == key]
        checks = Counter(row["screen"] for row in archive[key])
        selection = qualifications.get(key, {})
        failures_by_gate = Counter(outcome["result"] for outcome in selection.get("candidate_outcomes", [])
                                   if outcome["result"] != "BASELINE_CANDIDATE_REPLAYED")
        goals = [action.name for action in tasks[key].evaluation_criteria.actions or []]
        if entries:
            verdict = "ACCEPT_RULE_SUPPORTED"
            reason = "Original source replay and perturbation/recovery checked."
            ref = entries[0]["baseline_trace_ref"]
        else:
            ref = selection.get("baseline_trace_ref", "")
            verdict = "REVIEW"
            reason = failures.get(key)
            if not reason and not any(name.startswith(("cancel_", "modify_", "return_", "exchange_")) for name in goals):
                reason = "Read-only/refusal/hand-off task; write-confirmation constructor is inapplicable. Needs a case-specific baseline and perturbation."
            if not reason:
                reason = ("No screened trace met the policy-evidence replay gates" if failures_by_gate
                          else "No archived trace passed the initial score/terminal/write/protocol/confirmation screen")
            pending[key] = {"reason": reason, "archive_screen": dict(checks), "qualification_gates": dict(failures_by_gate),
                            "task_actions": goals, "qualification_ref": "expansion_qualifications.json"}
        rows.append({"mother_task_id": key, "write_tool": "; ".join(sorted(set(
                         name for name in goals if name.startswith(("cancel_", "modify_", "return_", "exchange_"))))),
                     "baseline_trace_ref": ref, "accepted_sample_ids": " ".join(e["sample_id"] for e in entries),
                     "categories_not_tested": existing.get(key, {}).get("categories_not_tested", "") if key in pilot_ids else "",
                     "verdict": verdict, "reason": reason, "archive_runs": len(archive[key]),
                     "screened_write_candidates": checks["READY_FOR_POLICY_REVIEW"],
                     "qualification_gate_failures": json.dumps(failures_by_gate)})
    with (ROOT / "coverage.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    accepted_path.write_text("".join(json.dumps(sample, ensure_ascii=False) + "\n" for sample in samples))
    dump("rejected.json", rejected)
    dump("remaining_review.json", pending)
    dump("summary.json", {"commit": COMMIT, "filtering_count": 95, "verified_mothers": 95 - len(pending),
                          "accepted": len(samples), "accepted_by_category": dict(Counter(s["category"] for s in samples)),
                          "rejected_episode_claims": len(rejected), "review_mothers": len(pending),
                          "archive_screened": sum(map(len, archive.values()))})
    print((ROOT / "summary.json").read_text())


if __name__ == "__main__":
    main()
