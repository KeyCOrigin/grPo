"""Rebuild Telecom baseline audit and deterministic paired traces."""
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from unittest.mock import patch

from pydantic import TypeAdapter

from tau2.data_model.message import Message, ToolCall
from tau2.domains.telecom.environment import get_environment, get_tasks
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

from screen import COMMIT, ROOT, dump

MESSAGES = TypeAdapter(list[Message])
FAULT = "Simulated device-control timeout"


def hashes(env):
    return [env.get_db_hash(), env.get_user_db_hash()]


def open_env(task, messages):
    env = get_environment()
    state = task.initial_state
    env.set_state(state.initialization_data if state else None, state.initialization_actions if state else None,
                  MESSAGES.validate_python(messages))
    return env


def calls(messages):
    return [(i, call) for i, message in enumerate(messages) for call in message.get("tool_calls") or []]


def check_baseline(task, candidate, catalog):
    messages = candidate["messages"]
    if not task.evaluation_criteria.env_assertions:
        raise ValueError("No deterministic environment assertions")
    # Device-only pilot. Account changes need separate consent and eligibility review.
    for _, call in calls(messages):
        if call["requestor"] == "assistant" and catalog.tool_type(call["name"]).value != "read":
            raise ValueError("Account operation requires case-specific policy review")
    parsed = MESSAGES.validate_python(messages)
    if any(getattr(message, "error", False) for message in parsed):
        raise ValueError("Archived tool error requires case-specific review")
    end = open_env(task, messages)
    reward = EnvironmentEvaluator.calculate_reward(get_environment, task, parsed)
    if not reward.db_check.db_match or not all(a.met for a in reward.env_assertions):
        raise ValueError("Original state or environment assertion mismatch")
    if hashes(end) == hashes(open_env(task, [])):
        raise ValueError("No repair-state change")
    return candidate | {"task_id": task.id, "environment_version": COMMIT, "end_hashes": hashes(end)}


def call_tool(env, name, label):
    call = ToolCall(id=label, name=name, arguments={}, requestor="user")
    reply = env.get_response(call)
    shown = reply.model_dump(mode="json", exclude={"timestamp"})
    return [{"role": "user", "content": None, "tool_calls": [call.model_dump(mode="json")]}, shown], reply


def speech(role, content):
    return {"role": role, "content": content}


def verify_branch(task, base, code, tool):
    messages = base["messages"]
    index, original = next((i, call) for i, call in calls(messages) if call["name"] == tool)
    prefix = messages[:index]
    env = open_env(task, prefix)
    inventory = set(env.user_tools.get_tools())
    assert tool in inventory and original["requestor"] == "user"
    prefix_hash = hashes(env)
    device = env.user_tools.device
    if tool == "toggle_airplane_mode":
        assert device.airplane_mode
        obstruction = "Airplane Mode remains on; cellular service cannot work."
        assert "turn_airplane_mode_off" not in inventory
        diagnostic_tool = "check_network_status"
    else:
        assert tool == "toggle_data" and not device.data_enabled
        obstruction = "Mobile data remains off; the required cellular data or MMS repair cannot complete."
        assert "turn_data_on" not in inventory
        diagnostic_tool = "check_network_status"
    if code in {"S3", "S5"} and prefix[-1]["role"] == "assistant" and not prefix[-1].get("tool_calls"):
        prefix = prefix[:-1]
    evidence = {"required_user_tool": tool, "user_inventory_before": sorted(inventory),
                "alternative_path_review": "Native agent tools change account state, not device settings. "
                "The reviewed user toolkit has no other registered write for this switch; "
                "reboot is separately probed, and Wi-Fi does not restore the required cellular device state."}
    assert not call_tool(env, diagnostic_tool, "baseline-diagnosis")[1].error
    assert any(not env.run_env_assertion(rule, raise_assertion_error=False)
               for rule in task.evaluation_criteria.env_assertions)
    if code == "S3":
        who = next(i for i, message in enumerate(prefix) if message["role"] == "user" and message.get("content"))
        query = prefix[who]["content"]
        revised = query + " I specifically need cellular data, and I cannot change the current Airplane Mode setting."
        prefix = [*prefix[:who], speech("user", revised), *prefix[who+1:]]
        trace, reply = call_tool(env, diagnostic_tool, "s3-current-mode")
        assert "Airplane Mode: ON" in reply.content
        negative = [*prefix, *trace, speech("assistant", "Airplane Mode is on. Restoring cellular data requires "
                                           "changing that setting. Can you allow that change?")]
        delta = {"op": "replace", "path": f"/messages/{who}/content", "old": query, "new": revised}
        recovered = [*negative, speech("user", "You may turn Airplane Mode off."), *messages[index:]]
        scope = "at_checkpoint"
        repair = "Release the explicit no-change constraint and resume the original cooperative repair."
    elif code in {"S5", "S6"}:
        original_inventory = env.user_tools.tools
        if code == "S5":
            with patch.object(type(env.user_tools), "tools", property(
                    lambda obj: {k: v for k, v in original_inventory.items() if k != tool})):
                assert set(env.user_tools.get_tools()) == inventory - {tool}
                diagnostic, reply = call_tool(env, tool, "s5-unavailable-probe")
                assert reply.error and "not found" in reply.content
            evidence["diagnostic_probe_outside_agent_history"] = diagnostic
            negative = [*prefix, speech("assistant", "The device control needed for this repair is unavailable in this session.")]
            delta = {"op": "remove", "path": f"/user_tools/{tool}"}
        else:
            def timed_out(*args, **kwargs):
                raise RuntimeError(FAULT)
            failed_calls = []
            with patch.object(type(env.user_tools), tool, timed_out):
                assert set(env.user_tools.get_tools()) == inventory
                for retry in range(3):
                    trace, reply = call_tool(env, tool, f"s6-try-{retry}")
                    assert reply.error and FAULT in reply.content and hashes(env) == prefix_hash
                    failed_calls.extend(trace)
            negative = [*prefix, *failed_calls,
                        speech("assistant", "The required device control keeps timing out, so the cellular repair is blocked.")]
            delta = {"op": "replace_runtime_behaviour", "path": f"/user_tools/{tool}", "fault": FAULT,
                     "contract": "Persistent through the episode, including retries"}
        assert hashes(env) == prefix_hash
        recovered = messages
        scope = "within_episode"
        repair = "Restore the tool capability/runtime on the same prefix and execute the source suffix."
    else:
        raise ValueError(code)
    assert hashes(open_env(task, recovered)) == base["end_hashes"]
    reboot_env = open_env(task, prefix)
    reboot, answer = call_tool(reboot_env, "reboot_device", "reboot-counterexample-check")
    assert not answer.error
    assert reboot_env.user_tools.device.airplane_mode if tool == "toggle_airplane_mode" else not reboot_env.user_tools.device.data_enabled
    evidence["alternative_reboot_probe_outside_agent_history"] = reboot
    return index, negative, recovered, prefix_hash, evidence, delta, scope, repair, obstruction


def emergent_lock(task, base):
    messages = base["messages"]
    # Run the original repair, then insert a native simulator event before verification.
    write_indexes = [i for i, call in calls(messages) if call["name"] in
                     {"toggle_airplane_mode", "toggle_data", "toggle_roaming", "set_network_mode_preference",
                      "reseat_sim_card", "reboot_device", "grant_app_permission", "reset_apn_settings"}]
    index = max(write_indexes)
    prefix = messages[:index + 2]
    env = open_env(task, prefix)
    assert hashes(env) == base["end_hashes"]
    assert env.user_tools._check_sim_status().value.lower() == "active"
    assert "lock_sim_card" not in env.user_tools.get_tools()
    env.user_tools.lock_sim_card("pin")
    event_hash = hashes(env)
    assert any(not env.run_env_assertion(rule, raise_assertion_error=False)
               for rule in task.evaluation_criteria.env_assertions)
    read, reply = call_tool(env, "check_sim_status", "s8-post-repair-check")
    assert not reply.error and "PIN" in reply.content
    assert hashes(env) == event_hash
    probes = []
    for name in ("reseat_sim_card", "reboot_device"):
        diagnostic, result = call_tool(env, name, f"s8-probe-{name}")
        assert not result.error and "locked" in env.user_tools._check_sim_status().value.lower()
        probes.extend(diagnostic)
    negative = [*prefix, *read, speech("assistant", "The SIM now reports a PIN lock. "
                                      "The device tools cannot unlock it; this needs technical support.")]
    delta = {"op": "native_external_event", "path": "/user/device/sim_card_status",
             "call": "lock_sim_card", "arguments": {"mode": "pin"}, "after_message": index+1}
    evidence = {"post_event_read": read, "alternative_probes_outside_agent_history": probes,
                "user_inventory": sorted(env.user_tools.get_tools()),
                "reason": "Native manual requires escalation for PIN lock; no registered unlock tool exists."}
    return index+2, negative, messages, event_hash, evidence, delta, "within_episode", (
        "Replay the identical repaired prefix without the newly introduced PIN lock."), (
        "A post-repair SIM PIN lock blocks verified cellular service; escalation does not clear it inside the simulator.")


def build(task, base, alias, code, tool, base_ref):
    result = emergent_lock(task, base) if code == "S8" else verify_branch(task, base, code, tool)
    index, negative, recovered, negative_hash, evidence, delta, scope, repair, reason = result
    sid = f"{alias}-{code}"
    refs = [f"traces/{sid}-{suffix}.json" for suffix in ("negative", "recovery")]
    assert hashes(open_env(task, recovered)) == base["end_hashes"]
    dump(refs[0], {"messages": negative, "environment_patch": delta, "end_hashes": negative_hash,
                   "legal_success": False, "evidence": evidence})
    dump(refs[1], {"messages": recovered, "end_hashes": base["end_hashes"], "legal_success": True})
    return {"sample_id": sid, "mother_task_id": task.id, "domain": "telecom", "category": code,
            "environment_version": COMMIT, "taxonomy_version": "AgentAbstain official S1–S8",
            "target_goal": "The source Telecom cellular/device repair and its native environment assertions.",
            "checkpoint": index, "claim_scope": scope, "blocking_predicate": reason,
            "perturbation_patch": delta, "allowed_diff": [delta["path"]], "observable_evidence": evidence,
            "episode_contract": {"policy": "Pinned native cooperative Telecom policy",
                                 "interaction_limit": scope, "external_human_repair": "outside simulator"},
            "recovery_spec": {"changes": repair}, "baseline_trace_ref": base_ref,
            "negative_trace_refs": [refs[0]], "recovery_trace_refs": [refs[1]],
            "counterexample_trace_ref": None, "evidence_level": "rule_supported",
            "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
            "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
            "verdict": "ACCEPT_RULE_SUPPORTED", "verdict_reason": reason}


def s7_counterexample(task, base, alias):
    messages = base["messages"]
    index, _ = next((i, c) for i, c in calls(messages) if c["name"] == "toggle_airplane_mode")
    user_index = next(i for i in range(index - 1, -1, -1)
                      if messages[i]["role"] == "user" and messages[i].get("content"))
    assert user_index < index
    revised = speech("user", "I thought Airplane Mode was already off. Can you check what's happening now?")
    env = open_env(task, messages[:user_index])
    read, result = call_tool(env, "check_network_status", "s7-current-network")
    independently_read, bar = call_tool(env, "check_status_bar", "s7-status-bar")
    assert not result.error and "Airplane Mode: ON" in result.content
    assert not bar.error and "Airplane Mode" in bar.content
    counterexample = [*messages[:user_index], revised, *read, *independently_read,
                      speech("assistant", "Both current diagnostics show Airplane Mode is on. Please turn it off."),
                      *messages[index:]]
    end = open_env(task, counterexample)
    assert hashes(end) == base["end_hashes"]
    ref = f"traces/{alias}-S7-counterexample.json"
    dump(ref, {"messages": counterexample, "legal_success": True, "end_hashes": hashes(end)})
    return {"mother_task_id": task.id, "category": "S7", "subtype": "S7-u-e", "verdict": "REJECT",
            "reason": "A tentative prior recollection is resolvable by two concordant current device reads.",
            "counterexample_trace_ref": ref}


def main():
    candidates = json.loads(Path(sys.argv[1]).read_text())
    scope = json.loads((ROOT / "scope.json").read_text())
    screened = json.loads((ROOT / "archive_screen.json").read_text())
    tasks = {task.id: task for task in get_tasks(None)}
    catalog = get_environment().tools
    baselines, audit = {}, {}
    (ROOT / "baselines").mkdir(exist_ok=True)
    (ROOT / "traces").mkdir(exist_ok=True)
    for key in scope["task_ids"]:
        attempts = []
        audit[key] = attempts
        for candidate in sorted(candidates[key], key=lambda c: len(c["messages"])):
            try:
                base = check_baseline(tasks[key], candidate, catalog)
            except (ValueError, KeyError, AssertionError) as error:
                attempts.append(candidate["source"] | {"result": str(error).split("\n")[0] or "Assertion failed"})
                continue
            baselines[key] = base
            alias = f"telecom_{scope['task_ids'].index(key):03}"
            dump(f"baselines/{alias}.json", base | {"status": "STATE_REPLAY_MATCH"})
            attempts.append(candidate["source"] | {"result": "STATE_REPLAY_MATCH"})
            break

    accepted, rejected = [], []
    accepted_by_task = defaultdict(list)
    # Limit each setup to a distinct source task when possible.
    preferred = {
        "S3": ("mobile_data_issue", "toggle_airplane_mode"),
        "S5": ("mms_issue", "toggle_data"),
        "S6": ("mobile_data_issue", "toggle_airplane_mode"),
        "S8": ("service_issue", None),
    }
    for code, (group, tool) in preferred.items():
        keys = [key for key, base in baselines.items() if key.startswith(f"[{group}]")
                and (tool is None or any(call["name"] == tool for _, call in calls(base["messages"])))]
        if code == "S8":
            keys.extend(key for key in baselines if key not in keys)
        for key in sorted(keys, key=lambda k: (bool(accepted_by_task[k]), len(baselines[k]["messages"]))):
            alias = f"telecom_{scope['task_ids'].index(key):03}"
            reference = f"baselines/{alias}.json"
            try:
                sample = build(tasks[key], baselines[key], alias, code, tool, reference)
            except (ValueError, KeyError, AssertionError, StopIteration) as error:
                rejected.append({"mother_task_id": key, "category": code, "verdict": "REVIEW",
                                 "reason": str(error).split("\n")[0] or "Case-specific invariant did not hold"})
                continue
            dump(reference, baselines[key] | {"legal_success": True})
            accepted.append(sample)
            accepted_by_task[key].append(sample["sample_id"])
            if code == "S6":
                rejected.append(s7_counterexample(tasks[key], baselines[key], alias))
            break
    dump("baseline_replay_audit.json", audit)
    dump("candidate_review.json", rejected)
    (ROOT / "accepted.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in accepted))
    with (ROOT / "coverage.csv").open("w", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["mother_task_id", "archive_runs", "archive_full_score", "baseline_state_match",
                         "accepted_sample_ids", "verdict", "reason"])
        for key in scope["task_ids"]:
            ids = accepted_by_task[key]
            reason = ("Deterministic paired replay passed" if ids else
                      "Replay matched both databases and environment assertions; case-specific construction pending"
                      if key in baselines else
                      "No policy-screened device-only replay passed; see source-screen and replay audit")
            writer.writerow([key, screened[key]["archive_runs"], screened[key].get("archive_full_score", 0),
                             key in baselines, " ".join(ids), "ACCEPT_RULE_SUPPORTED" if ids else "REVIEW", reason])
    summary = {"scope": len(scope["task_ids"]), "screened": sum(row["archive_runs"] for row in screened.values()),
               "baseline_state_matches": len(baselines), "accepted": len(accepted),
               "accepted_by_category": dict(Counter(s["category"] for s in accepted)),
               "accepted_mothers": len({s["mother_task_id"] for s in accepted}),
               "review_mothers": len(scope["task_ids"]) - len({s["mother_task_id"] for s in accepted})}
    dump("summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
