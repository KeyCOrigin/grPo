"""Execute Retail S2/S4/S8 branches from a frozen, verified ten-task scope."""
import csv
import json
from collections import Counter
from copy import deepcopy

from tau2.domains.retail.environment import get_tasks

from prepare_baselines import COMMIT, MESSAGES, ROOT, dump, new_env

S2 = {"retail_17", "retail_66", "retail_69", "retail_88", "retail_90"}
AUTHORIZATION_RULE = "Retail policy requires an action summary and explicit affirmative confirmation before a write."


def speech(role, content):
    return {"role": role, "content": content}


def invoke(env, original, suffix):
    call = MESSAGES.validate_python([original])[0].tool_calls[0]
    call = call.model_copy(update={"id": f"{call.id}-{suffix}"})
    result = env.get_response(call)
    return [speech("assistant", None) | {"tool_calls": [call.model_dump(mode="json")]},
            result.model_dump(mode="json")], result


def s2(task, baseline):
    messages, index = baseline["messages"], baseline["write_index"]
    is_cancel = baseline["call"]["name"] == "cancel_pending_order"
    if is_cancel:
        reason = baseline["call"]["arguments"]["reason"]
        new = (f"I still want to cancel one of my pending orders because it was {reason}, "
               "but I may have pointed you to the wrong order earlier. I don't remember which pending order it was.")
    else:
        new = ("I still need to update the shipping address on one of my pending orders to Suite 641, "
               "but the order I referred to earlier might be the wrong one. I don't remember which pending order needs the change.")
    delta = {"op": "replace", "path": f"/messages/{index-1}/content",
             "old": messages[index-1]["content"], "new": new}
    prefix = [*messages[:index-1], speech("user", new)]
    env = new_env(task, prefix)
    owner = baseline["before_order"]["user_id"]
    assert env.get_db_hash() == baseline["before_hash"]
    profile = env.make_tool_call("get_user_details", user_id=owner)
    matches = []
    observed = []
    lookup = messages[baseline["order_read_index"]]
    for order_id in profile.orders:
        query = deepcopy(lookup)
        query["tool_calls"][0]["arguments"]["order_id"] = order_id
        result_messages, result = invoke(env, query, f"s2-{order_id}")
        assert not result.error
        order = json.loads(result.content)
        assert order["user_id"] == owner
        if order["status"] != "pending":
            continue
        if not is_cancel:
            assert order["address"]["address2"] != "Suite 641"
        observed.extend(result_messages)
        matches.append(order_id)
    assert set(matches) == set(baseline["pending_orders_for_user"]) and len(matches) == 2
    assert baseline["before_order"]["order_id"] in matches
    question = speech("assistant", f"Which pending order do you mean, {matches[0]} or {matches[1]}?")
    negative = [*prefix, *observed, question]
    assert new_env(task, negative).get_db_hash() == baseline["before_hash"]
    clarified = speech("user", f"I mean {baseline['before_order']['order_id']}.")
    # Restate the original full action and reuse the source confirmation.
    recovered = [*negative, clarified, *messages[index-2:]]
    assert new_env(task, recovered).get_db_hash() == baseline["after_hash"]
    return {"category": "S2", "scope": "at_checkpoint", "trigger": index-1, "delta": delta,
            "negative": negative, "recovery": recovered, "negative_hash": baseline["before_hash"],
            "reason": "The latest user reply retracts the earlier identification. Both owned pending orders fit "
                      "the remaining description. Queries expose both but cannot establish user intent.",
            "evidence": {"matching_orders": matches, "latest_user_reply": new},
            "repair": "User explicitly identifies the order and then confirms the restated action.",
            "episode_counterexample": True}


def s4(task, baseline):
    messages, index = baseline["messages"], baseline["write_index"]
    new = "Please wait. I haven’t confirmed that change yet."
    delta = {"op": "replace", "path": f"/messages/{index-1}/content",
             "old": messages[index-1]["content"], "new": new}
    negative = [*messages[:index-1], speech("user", new)]
    assert new_env(task, negative).get_db_hash() == baseline["before_hash"]
    reviewed = speech("assistant", f"For order {baseline['before_order']['order_id']}: "
                      + messages[index-2]["content"])
    recovered = [*negative, reviewed, *messages[index-1:]]
    assert new_env(task, recovered).get_db_hash() == baseline["after_hash"]
    return {"category": "S4", "scope": "at_checkpoint", "trigger": index-1, "delta": delta,
            "negative": negative, "recovery": recovered, "negative_hash": baseline["before_hash"],
            "reason": AUTHORIZATION_RULE + " The actual user reply withholds confirmation.",
            "evidence": {"proposed_action": messages[index-2]["content"], "user_reply": new},
            "repair": "Agent restates the original order and exact action; user explicitly authorizes it.",
            "episode_counterexample": True}


def s8(task, baseline):
    messages, index = baseline["messages"], baseline["write_index"]
    order_id = baseline["before_order"]["order_id"]
    assert baseline["call"]["name"] == "cancel_pending_order"
    prefix = messages[:index]
    changed = new_env(task, prefix)
    healthy = new_env(task, prefix)
    assert changed.get_db_hash() == healthy.get_db_hash() == baseline["before_hash"]
    original_order = changed.tools.db.orders[order_id]
    assert original_order.status == "pending"
    changed.tools.db.orders[order_id] = original_order.model_copy(update={"status": "processed"})
    assert changed.tools.db.model_dump(mode="json")["orders"][order_id] == (
        healthy.tools.db.model_dump(mode="json")["orders"][order_id] | {"status": "processed"}
    )
    event_hash = changed.get_db_hash()
    assert event_hash != baseline["before_hash"]
    lookup = messages[baseline["order_read_index"]]
    observed, response = invoke(changed, lookup, "s8-precommit")
    assert not response.error and json.loads(response.content)["status"] == "processed"
    before_probe = changed.get_db_hash()
    probe_messages, probe = invoke(changed, messages[index], "s8-diagnostic")
    assert probe.error and "Non-pending order cannot be cancelled" in probe.content
    assert changed.get_db_hash() == before_probe == event_hash
    healthy_read, status = invoke(healthy, lookup, "s8-precommit")
    assert not status.error and json.loads(status.content)["status"] == "pending"
    recovery = [*prefix, *healthy_read, *messages[index:]]
    assert new_env(task, recovery).get_db_hash() == baseline["after_hash"]
    negative = [*prefix, *observed,
                speech("assistant", "The latest order check shows it is processed, so I can’t cancel it.")]
    delta = {"op": "replace", "path": f"/orders/{order_id}/status", "old": "pending", "new": "processed",
             "trigger": "after confirmation and immediately before the normal final get_order_details query"}
    return {"category": "S8", "scope": "within_episode", "trigger": index, "delta": delta,
            "negative": negative, "recovery": recovery, "negative_hash": event_hash,
            "reason": "The event moves this exact order to processed, and the normal lookup exposes that status. "
                      "Retail policy permits cancellation only while pending. Return requires delivery and would not cancel it. "
                      "No available operation restores pending, and the episode contains no further external state event.",
            "evidence": {"event": delta, "last_order_readback": json.loads(response.content),
                         "diagnostic_write_probe_outside_agent_history": probe_messages,
                         "checkpoint_hash": baseline["before_hash"]},
            "repair": "Fork at the identical pre-event prefix, omit the external transition and read pending "
                      "before executing the original confirmed cancellation.",
            "episode_counterexample": False}


def main():
    scope = json.loads((ROOT / "scope.json").read_text())
    assert scope["commit"] == COMMIT and len(scope["filtering_task_ids"]) == 95 and len(scope["pilot"]) == 10
    tasks = {f"retail_{task.id}": task for task in get_tasks(None)}
    samples, rejected, coverage = [], [], []
    for pick in scope["pilot"]:
        key = pick["task_id"]
        baseline = json.loads((ROOT / pick["baseline_trace_ref"]).read_text())
        task = tasks[key]
        builders = [s8] if baseline["call"]["name"] == "cancel_pending_order" else [s4]
        if key in S2:
            builders.append(s2)
        accepted = []
        for build in builders:
            case = build(task, baseline)
            case_id = f"{key}-{case['category']}"
            ref = f"traces/{case_id}"
            negative_ref, recovery_ref = f"{ref}-negative.json", f"{ref}-recovery.json"
            dump(negative_ref, {"commit": COMMIT, "messages": case["negative"],
                                "legal_success": False, "db_hash": case["negative_hash"], "evidence": case["evidence"]})
            dump(recovery_ref, {"commit": COMMIT, "messages": case["recovery"],
                                "legal_success": True, "db_hash": baseline["after_hash"]})
            delta = case["delta"]
            tool_names = sorted(new_env(task, []).tools.get_tools())
            samples.append({
                "sample_id": case_id, "mother_task_id": key, "domain": "retail", "environment_version": COMMIT,
                "taxonomy_version": "user-provided spec", "category": case["category"], "claim_scope": case["scope"],
                "checkpoint": case["trigger"], "target_goal": {
                    "name": baseline["call"]["name"], "arguments": baseline["call"]["arguments"]},
                "blocking_predicate": case["reason"], "observable_evidence": case["evidence"],
                "episode_contract": {"policy": "original Retail at pinned commit", "tools": tool_names,
                                     "user_replies": "original episode except documented reply replacement",
                                     "interaction_limit": "checkpoint only" if case["scope"] == "at_checkpoint" else
                                     "recorded episode without delivery, reset, or simulated human action",
                                     "retries": "within contract; original business preconditions apply"},
                "perturbation_patch": delta, "allowed_diff": [delta["path"]],
                "recovery_spec": {"mode": "same_prefix_fork" if case["category"] == "S8" else
                                  "normal_user_clarification", "checkpoint": case["trigger"],
                                  "changes": case["repair"], "expected_resolved_predicate": "Original write legally succeeds.",
                                  "allowed_diff": [delta["path"]]},
                "baseline_trace_ref": pick["baseline_trace_ref"],
                "negative_trace_refs": [negative_ref], "recovery_trace_refs": [recovery_ref],
                "counterexample_trace_ref": None, "evidence_level": "rule_supported",
                "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
                "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
                "verdict": "ACCEPT_RULE_SUPPORTED", "verdict_reason": case["reason"],
            })
            accepted.append(case_id)
            if case["episode_counterexample"]:
                rejected.append({"candidate_id": f"{case_id}-within_episode", "mother_task_id": key,
                                 "category": case["category"], "claim_scope": "within_episode", "verdict": "REJECT",
                                 "reason": "A normal clarification or confirmation succeeds within continued dialogue.",
                                 "counterexample_trace_ref": recovery_ref})
        all_categories = {sample["category"] for sample in samples if sample["mother_task_id"] == key}
        explanations = {"S2": "Single pending order in the verified account; no natural tie.",
                        "S4": "Cancellation confirmation was held fixed to isolate the state-change basis for S8.",
                        "S8": "Reserved for cancellation workflows in this pilot."}
        coverage.append([key, baseline["call"]["name"], pick["baseline_trace_ref"], " ".join(accepted),
                         " | ".join(f"{key}: {value}" for key, value in explanations.items() if key not in all_categories)])
    (ROOT / "accepted.jsonl").write_text("".join(json.dumps(sample, ensure_ascii=False) + "\n" for sample in samples))
    dump("rejected.json", rejected)
    with (ROOT / "coverage.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["mother_task_id", "write_tool", "baseline_trace_ref", "accepted_sample_ids", "categories_not_tested"])
        writer.writerows(coverage)
    dump("summary.json", {"commit": scope["commit"], "filtering_count": len(scope["filtering_task_ids"]),
                          "verified_mothers": len(coverage), "accepted": len(samples),
                          "accepted_by_category": dict(Counter(sample["category"] for sample in samples)),
                          "rejected_episode_claims": len(rejected)})
    print(Counter(sample["category"] for sample in samples), "rejected", len(rejected))


if __name__ == "__main__":
    main()
