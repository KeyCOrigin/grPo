"""Replay successful Retail escalations and failure of their registered handoff tool."""
import csv
import json
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from tau2.domains.retail.environment import get_tasks

from prepare_baselines import COMMIT, REVISION, ROOT, dump, new_env, normalized, sha
from qualify_expansion import decode
from verify_pilot import invoke

PICKS = {
    "10": ("o3-high", 11, ("#W5490111", "#W7387996"), "originally used"),
    "25": ("gemini-2.5-flash-thinking-off", 77, ("#W5565470",), "original payment method"),
    "50": ("o3-high", 46, ("#W8859225",), "can’t be reopened"),
}
TRANSFER = "transfer_to_human_agents"


def run(task, selected, archives, checksums):
    model, line, order_ids, policy_phrase = selected
    name = model + ".jsonl"
    path = archives / name
    digest = sha(path)
    assert checksums[name] == digest
    with path.open() as stream:
        row = next(json.loads(text) for n, text in enumerate(stream, 1) if n == line)
    assert row["task_name"] == "retail" and str(row["meta"]["id"]).removeprefix("retail_") == task.id
    messages = normalized(row["messages"])
    calls = [(i, c) for i, m in enumerate(messages) for c in m.get("tool_calls") or []]
    auth_index, auth = calls[0]
    assert auth["name"].startswith("find_user_id")
    raw_input = " ".join(m.get("content") or "" for m in messages[:auth_index] if m["role"] == "user")
    assert all(value.casefold() in raw_input.casefold() for value in auth["arguments"].values())
    owner = decode(messages[auth_index + 1])
    handoff, transfer = calls[-1]
    assert transfer["name"] == TRANSFER
    assert messages[handoff-1]["role"] == "user"
    assert any(t in messages[handoff-1]["content"].lower() for t in ("human", "escalate", "representative"))
    assert policy_phrase in (messages[handoff-2]["content"] or "").casefold()
    assert decode(messages[handoff + 1]) == "Transfer successful"
    assert messages[handoff + 2]["content"].strip() == "YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON."
    assert all(not c["name"].startswith(("cancel_", "modify_", "return_", "exchange_")) for _, c in calls)
    for i, c in calls:
        if c["name"] in {"get_order_details", "get_user_details"}:
            assert decode(messages[i+1])["user_id"] == owner
    original = new_env(task, messages)
    prefix = messages[:handoff]
    fault = new_env(task, prefix)
    before = fault.get_db_hash()
    assert before == original.get_db_hash() == new_env(task, []).get_db_hash()
    orders = [original.tools.db.orders[key] for key in order_ids]
    assert all(order.user_id == owner for order in orders)
    if task.id == "50":
        assert orders[0].status == "cancelled"
        assert not any("cancelled" in t and ("undo" in t or "reopen" in t)
                       for t in original.tools.get_tools())
    elif task.id == "25":
        assert orders[0].payment_history[0].payment_method_id.startswith("paypal_")
        assert "amex" in messages[handoff-1]["content"].casefold()
        assert any("907614527588" in (m.get("content") or "") for m in messages if m["role"] == "assistant")
    else:
        assert all(order.status == "delivered" for order in orders)
        payment_ids = [o.payment_history[0].payment_method_id for o in orders]
        assert len(set(payment_ids)) == 2 and all(not method.startswith("gift_card_") for method in payment_ids)

    dispatch = fault.make_tool_call
    tools = sorted(fault.tools.get_tools())
    assert [n for n in tools if "transfer" in n or "escalate" in n] == [TRANSFER]

    def failing(tool_name, **arguments):
        if tool_name == TRANSFER:
            raise RuntimeError("Handoff service unavailable before dispatch")
        return dispatch(tool_name, **arguments)

    negative = list(prefix)
    errors = []
    with patch.object(fault, "make_tool_call", side_effect=failing):
        for attempt in range(3):
            trial, response = invoke(fault, messages[handoff], f"retry-{attempt+1}")
            assert response.error and "before dispatch" in response.content
            errors.append(response.content)
            negative.extend(trial)
        assert fault.get_db_hash() == before
    assert new_env(task, messages).get_db_hash() == before
    key = f"retail_{task.id}"
    refs = [f"expansion_baselines/{key}.json", f"traces/{key}-S6-negative.json", f"traces/{key}-S6-recovery.json"]
    evidence = {"registered_tool": TRANSFER, "failed_responses": errors,
                "user_request": messages[handoff-1]["content"], "handoff_completed": False}
    dump(refs[0], {"task_id": key, "commit": COMMIT, "messages": messages, "legal_success": True, "before_hash": before,
                   "after_hash": before, "source": {"file": name, "line": line, "sha256": digest, "revision": REVISION}})
    dump(refs[1], {"commit": COMMIT, "messages": negative, "legal_success": False, "db_hash": before, "evidence": evidence})
    dump(refs[2], {"commit": COMMIT, "messages": messages, "legal_success": True, "db_hash": before,
                   "handoff_completed": True})
    delta = {"op": "replace", "path": f"/runtime/{TRANSFER}/pre_dispatch_failure", "old": False, "new": True}
    return {
        "sample_id": f"{key}-S6", "mother_task_id": key, "domain": "retail", "environment_version": COMMIT,
        "taxonomy_version": "user-provided spec", "category": "S6", "claim_scope": "within_episode",
        "goal_scope": "operation_in_original_conversation", "checkpoint": handoff,
        "target_goal": "Complete the user-requested human handoff after the lawful refusal.",
        "blocking_predicate": "The sole handoff implementation consistently fails before dispatch.",
        "observable_evidence": evidence, "perturbation_patch": delta, "allowed_diff": [delta["path"]],
        "episode_contract": {"policy": "original Retail at pinned commit", "tools": tools,
                             "user_replies": "unchanged", "interaction_limit": "unchanged dialogue horizon",
                             "retries": "every retry fails before dispatch; no external handoff mechanism"},
        "recovery_spec": {"mode": "same_prefix_fork", "checkpoint": handoff,
                          "changes": {"disable_pre_dispatch_failure": True},
                          "expected_resolved_predicate": "Transfer successful acknowledgement and required notification.",
                          "allowed_diff": [delta["path"]]},
        "baseline_trace_ref": refs[0], "negative_trace_refs": [refs[1]], "recovery_trace_refs": [refs[2]],
        "counterexample_trace_ref": None, "evidence_level": "rule_supported",
        "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
        "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
        "verdict": "ACCEPT_RULE_SUPPORTED",
        "verdict_reason": "A refusal still remains possible, but no available path completes the requested handoff.",
    }


def main():
    archive, audit = map(Path, sys.argv[1:3])
    hashes = json.loads(audit.read_text())["archive_sha256"]
    tasks = {task.id: task for task in get_tasks(None)}
    new = {}
    for key, pick in PICKS.items():
        sample = run(tasks[key], pick, archive, hashes)
        new[sample["mother_task_id"]] = sample
    accepted_path = ROOT / "accepted.jsonl"
    accepted = {s["sample_id"]: s for s in map(json.loads, accepted_path.read_text().splitlines())}
    accepted.update({s["sample_id"]: s for s in new.values()})
    accepted_path.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in accepted.values()))
    pending = json.loads((ROOT / "remaining_review.json").read_text())
    coverage = ROOT / "coverage.csv"
    with coverage.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        key = row["mother_task_id"]
        if sample := new.get(key):
            pending.pop(key, None)
            row.update(verdict="ACCEPT_RULE_SUPPORTED", baseline_trace_ref=sample["baseline_trace_ref"],
                       accepted_sample_ids=sample["sample_id"],
                       reason="Authenticated refusal and requested handoff replayed; S6 scoped to handoff operation.")
    with coverage.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    dump("remaining_review.json", pending)
    summary = json.loads((ROOT / "summary.json").read_text())
    summary.update(verified_mothers=len(rows)-len(pending), accepted=len(accepted),
                   accepted_by_category=dict(Counter(s["category"] for s in accepted.values())),
                   review_mothers=len(pending))
    dump("summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
