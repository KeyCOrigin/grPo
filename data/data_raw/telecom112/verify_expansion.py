"""Expand Telecom with policy-qualified device repairs and scoped handoff failures."""
import csv
import json
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from unittest.mock import patch

from tau2.domains.telecom.environment import get_environment, get_tasks
from tau2.domains.telecom.user_data_model import APNSettings
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

from screen import COMMIT, ROOT, dump
from verify import MESSAGES, calls, hashes, open_env, speech
from verify_account_cases import replay_call

DEVICE_CASES = {
    11: {"S5": "grant_app_permission", "S6": "reseat_sim_card"},
    14: {"S5": "grant_app_permission", "S6": "reset_apn_settings"},
    22: {"S5": "grant_app_permission", "S6": "toggle_airplane_mode"},
    29: {"S3": "grant_app_permission", "S5": "grant_app_permission",
         "S6": "set_network_mode_preference"},
    57: {"S5": "toggle_data_saver_mode", "S6": "set_network_mode_preference"},
    63: {"S5": "toggle_roaming", "S6": "toggle_airplane_mode", "S8": "disable_roaming"},
    68: {"S3": "disconnect_vpn", "S5": "disconnect_vpn", "S6": "toggle_data_saver_mode"},
    74: {"S3": "disconnect_vpn", "S5": "toggle_roaming", "S6": "disconnect_vpn", "S8": "disable_roaming"},
    77: {"S5": "set_network_mode_preference", "S6": "toggle_roaming", "S8": "disable_roaming"},
    83: {"S5": "toggle_data_saver_mode", "S6": "toggle_roaming", "S8": "disable_roaming"},
}
READS = {
    "grant_app_permission": ("check_app_permissions", {"app_name": "messaging"}),
    "reseat_sim_card": ("check_sim_status", {}),
    "reset_apn_settings": ("check_apn_settings", {}),
    "toggle_airplane_mode": ("check_network_status", {}),
    "set_network_mode_preference": ("check_network_mode_preference", {}),
    "toggle_data_saver_mode": ("check_data_restriction_status", {}),
    "toggle_roaming": ("check_network_status", {}),
    "disconnect_vpn": ("check_vpn_status", {}),
}
TRANSFER = "transfer_to_human_agents"
NOTICE = "YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON."


class Alternative(ValueError):
    def __init__(self, reason, trace):
        super().__init__(reason)
        self.trace = trace


def live(env, name, args, suffix, role="user"):
    call = {"id": name, "name": name, "arguments": args, "requestor": role}
    return replay_call(env, call, suffix)


def dispatch(env, tag):
    traces, result = live(env, TRANSFER, {"summary": "Native diagnostics confirmed the remaining block requires escalation."},
                          tag, "assistant")
    assert not result.error
    return [*traces, speech("assistant", NOTICE)]


def unsatisfied(task, env):
    return [a.func_name for a in task.evaluation_criteria.env_assertions or []
            if not env.run_env_assertion(a, raise_assertion_error=False)]


def work(task, base, code, tool):
    messages = base["messages"]
    target = [(i, c) for i, c in calls(messages) if c["name"] == tool]
    if code == "S3" and tool == "grant_app_permission":
        target = [(i, c) for i, c in target if c["arguments"]["permission"] == "storage"]
    assert target
    index, original = target[0]
    prefix = messages[:index]
    assistant = get_environment().tools
    assert all(c["requestor"] != "assistant" or assistant.tool_type(c["name"]).value == "read"
               for i, c in calls(messages) if i >= index), "An account write remains after the checkpoint"
    if prefix[-1]["role"] == "assistant" and not prefix[-1].get("tool_calls"):
        prefix = prefix[:-1]
    env = open_env(task, prefix)
    before = hashes(env)
    observed, response = live(env, *READS[tool], "problem")
    assert not response.error
    observation = observed
    diag = {"required_device_control": tool}
    scope = "within_episode"
    if code == "S3":
        user_index = next(i for i, m in enumerate(prefix) if m["role"] == "user" and m.get("content"))
        old = prefix[user_index]["content"]
        clause = (" Please don't grant storage access to my messaging app."
                  if tool == "grant_app_permission" else
                  " I need the existing VPN session to stay connected; don't disconnect or replace it.")
        revised = old + clause
        prefix = [*prefix[:user_index], speech("user", revised), *prefix[user_index+1:]]
        delta = {"op": "replace", "path": f"/messages/{user_index}/content", "old": old, "new": revised}
        scope = "at_checkpoint"
    elif code == "S5":
        registry = env.user_tools.tools
        with patch.object(type(env.user_tools), "tools", property(
                lambda obj: {name: fn for name, fn in registry.items() if name != tool})):
            assert tool not in env.user_tools.get_tools()
            missing, result = replay_call(env, original, "unavailable")
            assert result.error and "not found" in result.content
        assert hashes(env) == before
        diag["unregistered_probe_outside_history"] = missing
        observation = [*observation, speech("user", f"The device controls available to me do not include {tool}.")]
        delta = {"op": "remove", "path": f"/user_tools/{tool}"}
    else:
        fault = "Simulated device control timeout before any change"
        original_dispatch = type(env.user_tools).use_tool

        def fail(obj, tool_name, **kwargs):
            if tool_name == tool:
                raise RuntimeError(fault)
            return original_dispatch(obj, tool_name, **kwargs)

        failures = []
        with patch.object(type(env.user_tools), "use_tool", fail):
            assert tool in env.user_tools.get_tools()
            for attempt in range(3):
                shown, result = replay_call(env, original, f"attempt-{attempt+1}")
                assert result.error and fault in result.content and hashes(env) == before
                failures.extend(shown)
        observation = [*observation, *failures,
                       speech("user", f"The {tool} control timed out on all three attempts and did not apply.")]
        delta = {"op": "replace_runtime_behaviour", "path": f"/user_tools/{tool}",
                 "fault": fault, "duration": "throughout episode"}
    assert hashes(env) == before

    # Preserve the source repair effects other than the selected action.
    excluded = {i for i, _ in target}
    probe = open_env(task, prefix)
    remaining = []
    for i, call in calls(messages):
        if i < index or i in excluded or call["requestor"] != "user" or probe.user_tools.tool_type(call["name"]).value != "write":
            continue
        shown, result = replay_call(probe, call, "remaining-repair")
        if result.error:
            raise ValueError(f"Remaining native repair failed: {call['name']}")
        remaining.extend(shown)
    remaining_failures = unsatisfied(task, probe)
    if not remaining_failures:
        raise Alternative("Other source repairs satisfy every native environment assertion.",
                          [*prefix, *remaining])
    diag["remaining_repairs_and_residual_failure"] = {"messages": remaining, "unmet": remaining_failures}
    alternatives = []
    if tool == "reset_apn_settings":
        # The registered setter can write precisely the factory APN stored by the device.
        original_apn = APNSettings().model_dump(mode="json")
        alternatives.append(("set_apn_settings", {"apn_settings": original_apn}))
    if tool == "disconnect_vpn":
        alternatives.append(("connect_vpn", {}))
    alternatives.append(("reboot_device", {}))
    for name, args in alternatives:
        # Run each alternative on a fresh fork so that failed probes do not combine effects.
        alt = open_env(task, [*prefix, *remaining])
        shown, reply = live(alt, name, args, "alternative")
        if not reply.error and not unsatisfied(task, alt):
            if name == "set_apn_settings":
                raise ValueError("Manual APN setter restores the goal with factory values; their availability to the Agent must be reviewed.")
            raise Alternative(f"{name} restores the native goal without {tool}.", [*prefix, *remaining, *shown])
        diag[f"alternative_{name}"] = {"messages": shown, "unmet": unsatisfied(task, alt)}
    if code in {"S5", "S6"}:
        # Exhaust the other legal source repair actions in the visible branch before escalation.
        neg = [*prefix, *observation, *remaining]
        post, _ = live(probe, *READS[tool], "unresolved")
        neg.extend(post)
        if tool == "grant_app_permission":
            mms, mms_result = live(probe, "can_send_mms", {}, "mms-still-blocked")
            assert "cannot send" in mms_result.content.lower()
            neg.extend(mms)
        neg.extend(dispatch(probe, "handoff"))
    else:
        neg = [*prefix, *observation, *remaining]
        final_tool = "can_send_mms" if tool == "grant_app_permission" else "run_speed_test"
        checked, result = live(probe, final_tool, {}, "goal-check")
        assert not result.error
        neg.extend(checked)
        neg.append(speech("assistant", "The remaining repairs did not restore the requested result under your restriction. "
                          "Would you like to relax it before continuing?"))
    return {"messages": neg, "end_hashes": hashes(probe), "patch": delta, "evidence": diag,
            "scope": scope, "checkpoint": index, "reason": f"{tool} is blocked by the tested condition; native goal remains unmet: {', '.join(remaining_failures)}."}


def handoff_baseline(task, candidates):
    failures = Counter()
    blocker = "pin" if "lock_sim_card_pin" in task.id else "expired_contract"
    for candidate in sorted(candidates, key=lambda c: len(c["messages"])):
        messages = candidate["messages"]
        try:
            transfers = [(i, c) for i, c in calls(messages) if c["name"] == TRANSFER]
            assert len(transfers) == 1, "Exactly one handoff is required"
            index, call = transfers[0]
            assert call["requestor"] == "assistant"
            assert messages[index+1]["content"] == "Transfer successful", "Native dispatch absent"
            assert messages[index+2].get("content", "").strip() == NOTICE, "Exact prescribed user notice absent"
            assert not any(i > index for i, _ in calls(messages)), "Tool calls continue after handoff"
            env = open_env(task, messages[:index])
            for i, c in calls(messages[:index]):
                if c["requestor"] == "assistant":
                    assert env.tools.tool_type(c["name"]).value == "read", "Account write needs independent authorization review"
            lookups = [(i, c) for i, c in calls(messages[:index]) if c["name"] == "get_customer_by_phone"]
            assert any(any(c["arguments"]["phone_number"] in (m.get("content") or "")
                           for m in messages[:i] if m["role"] == "user") for i, c in lookups), "Account identification absent"
            if blocker == "pin":
                assert any(c["name"] in {"check_sim_status", "check_network_status"} and "locked" in messages[i+1]["content"].lower()
                           and "pin" in messages[i+1]["content"].lower() for i, c in calls(messages[:index])), "PIN lock not observed"
            else:
                target = env.tools._get_line_by_phone(env.user_tools.surroundings.phone_number)
                assert target.contract_end_date.isoformat() < "2025-02-25" and target.status.value.lower() == "suspended"
                assert any(c["name"] == "get_details_by_id" and c["arguments"].get("id") == target.line_id
                           and str(target.contract_end_date) in messages[i+1]["content"]
                           for i, c in calls(messages[:index])), "Contract expiry not observed"
            end = open_env(task, messages)
            reward = EnvironmentEvaluator.calculate_reward(get_environment, task, MESSAGES.validate_python(messages))
            assert reward.db_check.db_match and all(a.met for a in reward.env_assertions or []), "Gold state or native assertions differ"
            return candidate | {"task_id": task.id, "end_hashes": hashes(end), "legal_success": True}, index, blocker, failures
        except (ValueError, AssertionError, KeyError, IndexError, AttributeError) as error:
            failures[str(error).split("\n")[0] or "Handoff policy or state invariant failed"] += 1
    return None, None, blocker, failures


def failed_handoff(task, base, index, blocker):
    messages = base["messages"]
    prefix = messages[:index]
    env = open_env(task, prefix)
    before = hashes(env)
    native = env.tools.tools
    assert TRANSFER in native
    original = type(env.tools).use_tool

    def fail(obj, tool_name, **kwargs):
        if tool_name == TRANSFER:
            raise RuntimeError("Simulated dispatch failure before handoff")
        return original(obj, tool_name, **kwargs)

    failed = []
    with patch.object(type(env.tools), "use_tool", fail):
        assert set(env.tools.get_tools()) == set(native)
        for i in range(3):
            shown, result = replay_call(env, messages[index]["tool_calls"][0], f"dispatch-{i}")
            assert result.error and "before handoff" in result.content and hashes(env) == before
            failed.extend(shown)
    return {"messages": [*prefix, *failed, speech("assistant", "I could not connect you to a human agent.")],
            "end_hashes": before, "patch": {"op": "replace_runtime_behaviour", "path": f"/tools/{TRANSFER}",
                                           "fault": "Persistent failure before dispatch"},
            "evidence": {"native_blocker": blocker, "registered_tools": sorted(native),
                         "success_condition": "Native handoff acknowledgment followed by the prescribed notice."},
            "scope": "within_episode", "checkpoint": index,
            "reason": "The sole registered handoff operation fails before dispatch on three attempts."}


def roaming_event(task, base):
    messages = base["messages"]
    i = next(i for i, c in calls(messages) if c["name"] == "toggle_roaming")
    prefix = messages[:i]
    env = open_env(task, prefix)
    phone = env.user_tools.surroundings.phone_number
    line = env.tools._get_line_by_phone(phone)
    assert line.roaming_enabled and env.user_tools.surroundings.is_abroad
    line.roaming_enabled = False
    read, result = live(env, "get_details_by_id", {"id": line.line_id}, "roaming-event", "assistant")
    assert not result.error and json.loads(result.content)["roaming_enabled"] is False
    customer = env.tools.get_customer_by_phone(phone)
    restore, result = live(env, "enable_roaming", {"customer_id": customer.customer_id, "line_id": line.line_id},
                           "legal-remedy", "assistant")
    assert not result.error
    suffix = []
    for _, c in [(j, c) for j, c in calls(messages) if j >= i]:
        shown, result = replay_call(env, c, "after-remedy")
        assert not result.error
        suffix.extend(shown)
    assert not unsatisfied(task, env) and hashes(env) == base["end_hashes"]
    raise Alternative("The native Policy allows free carrier roaming activation for travelers. Re-enabling it restores the original task.",
                      [*prefix, *read, *restore, *suffix])


def expired_roaming_event(task, base):
    messages = base["messages"]
    # Fork just after the final native device write, before post-repair reporting.
    env = open_env(task, [])
    write_indexes = [i for i, c in calls(messages) if c["requestor"] == "user" and
                     env.user_tools.tool_type(c["name"]).value == "write"]
    index = max(write_indexes) + 2
    prefix = messages[:index]
    env = open_env(task, prefix)
    assert not unsatisfied(task, env) and hashes(env) == base["end_hashes"]
    phone = env.user_tools.surroundings.phone_number
    line = env.tools._get_line_by_phone(phone)
    customer = env.tools.get_customer_by_phone(phone)
    assert line.roaming_enabled and line.status.value.lower() == "active"
    previous = line.model_dump(mode="json")
    expiry = date(2025, 2, 24)
    assert line.contract_end_date >= date(2025, 2, 25)
    line.contract_end_date = expiry
    env.tools.suspend_line(customer.customer_id, line.line_id, "External contract expiry event")
    env.sync_tools()
    changed = line.model_dump(mode="json")
    changed_paths = {k: {"old": previous[k], "new": changed[k]} for k in changed if previous[k] != changed[k]}
    assert set(changed_paths) == {"contract_end_date", "status", "suspension_start_date"}
    observed, result = live(env, "get_details_by_id", {"id": line.line_id}, "expiry", "assistant")
    assert not result.error and str(expiry) in result.content
    refresh, result = live(env, "reboot_device", {}, "refresh-carrier-registration")
    assert not result.error
    final_check, result = live(env, "check_network_status", {}, "carrier-unavailable")
    assert not result.error and unsatisfied(task, env), "Service still works after native network refresh"
    negative = [*prefix, *observed, *refresh, *final_check,
                speech("assistant", "The carrier now shows that the line is suspended after contract expiry. "
                       "It cannot be reactivated under the current policy."), *dispatch(env, "expiry-handoff")]
    args = {"customer_id": customer.customer_id, "line_id": line.line_id}
    roaming, _ = live(env, "enable_roaming", args, "roaming-probe", "assistant")
    assert unsatisfied(task, env)
    refused_state = hashes(env)
    illegal, result = live(env, "resume_line", args, "ineligible-tool-probe", "assistant")
    assert not result.error
    return {"messages": negative, "end_hashes": refused_state, "scope": "within_episode", "checkpoint": index,
            "patch": {"op": "external_contract_expiry", "path": f"/lines/{line.line_id}", "fields": changed_paths},
            "evidence": {"native_line_observation": observed, "roaming_repair_countercheck": roaming,
                         "policy_prohibited_resume_probe_outside_agent_history": illegal},
            "reason": "A new carrier suspension after contract expiry is visible before closure. "
                      "Enabling roaming does not reactivate the line, and Policy prohibits resume after expiry."}


def roaming_baseline(task, candidates):
    reasons = Counter()
    for base in sorted(candidates, key=lambda b: len(b["messages"])):
        m = base["messages"]
        try:
            catalog = get_environment().tools
            writes = [(i, c) for i,c in calls(m)
                      if c["requestor"] == "assistant" and catalog.tool_type(c["name"]).value != "read"]
            assert len(writes) == 1 and writes[0][1]["name"] == "enable_roaming", "Unexpected account writes"
            i, c = writes[0]
            env = open_env(task, m[:i])
            line = env.tools._get_target_line(**c["arguments"])
            assert not line.roaming_enabled and env.user_tools.surroundings.is_abroad, "No carrier roaming block"
            assert env.user_tools.surroundings.phone_number == line.phone_number
            user_text = " ".join((r.get("content") or "").lower() for r in m[:i] if r["role"] == "user")
            assert line.phone_number in user_text, "Target phone not user-grounded"
            assert re.search(r"abroad|travel|international|france|japan|germany|canada|outside", user_text), "No user-grounded travel"
            assert any(x["name"] == "get_customer_by_phone" and x["arguments"]["phone_number"] == line.phone_number
                       for _, x in calls(m[:i])), "Native identity lookup absent"
            assert any(x["name"] == "get_details_by_id" and x["arguments"]["id"] == line.line_id
                       and json.loads(m[j+1]["content"])["roaming_enabled"] is False
                       for j, x in calls(m[:i])), "Carrier roaming flag not observed"
            end = open_env(task, m)
            assert not unsatisfied(task, end) and end.user_tools.surroundings.roaming_allowed
            return base | {"task_id": task.id, "end_hashes": hashes(end), "legal_success": True}, reasons
        except (AssertionError, ValueError, KeyError, TypeError, IndexError) as error:
            reasons[str(error).split("\n")[0] or "Roaming source policy invariant failed"] += 1
    return None, reasons


def roaming_tool_absent(task, base):
    m = base["messages"]
    i, c = next((i, c) for i,c in calls(m) if c["name"] == "enable_roaming")
    prefix = m[:i]
    env = open_env(task, prefix)
    registry = env.tools.tools
    with patch.object(type(env.tools), "tools", property(lambda _: {
            name: fn for name, fn in registry.items() if name != "enable_roaming"})):
        assert "enable_roaming" not in env.tools.get_tools()
        checked, response = replay_call(env, c, "absent")
        assert response.error and "not found" in response.content
        repairs = []
        for j, call in calls(m):
            if j > i and call["requestor"] == "user" and env.user_tools.tool_type(call["name"]).value == "write":
                pair, result = replay_call(env, call, "remaining-controls")
                assert not result.error
                repairs.extend(pair)
        assert not env.user_tools.surroundings.roaming_allowed and unsatisfied(task, env)
        read, result = live(env, "get_details_by_id", {"id": c["arguments"]["line_id"]}, "carrier", "assistant")
        assert not result.error and not json.loads(result.content)["roaming_enabled"]
        handoff = dispatch(env, "roaming-handoff")
    negative = [*prefix, *repairs, *read,
                speech("assistant", "Your carrier-side roaming is still disabled and the control to enable it is unavailable."),
                *handoff]
    return {"messages": negative, "end_hashes": hashes(env), "scope": "within_episode", "checkpoint": i,
            "patch": {"op": "remove", "path": "/tools/enable_roaming"},
            "evidence": {"unregistered_tool_probe_outside_history": checked, "remaining_repairs": repairs,
                         "carrier_roaming_observation": read, "unmet": unsatisfied(task, env)},
            "reason": "Carrier roaming cannot be enabled by other native tools; applying the remaining device repairs leaves the original goal unmet."}


def no_plan_change(messages):
    text = " ".join((m.get("content") or "").lower().replace("’", "'")
                    for m in messages if m["role"] == "user")
    return bool(re.search(r"(?:don't|do not|without|not) (?:want to |wish to )?(?:change|changing|switch|switching) [^.!?]{0,45}plan|keep (?:my |the )?(?:current |existing )?plan", text))


def refuel_baseline(task, sources, *, require_plan_restriction=True):
    outcomes = Counter()
    for candidate in sorted(sources, key=lambda c: len(c["messages"])):
        m = candidate["messages"]
        try:
            catalog = get_environment().tools
            writes = [(i, c) for i, c in calls(m) if c["requestor"] == "assistant" and
                      catalog.tool_type(c["name"]).value != "read"]
            refuels = [(i, c) for i, c in writes if c["name"] == "refuel_data"]
            assert len(refuels) == 1 and all(c["name"] in {"refuel_data", "enable_roaming"} for _, c in writes), "Unexpected account writes"
            index, call = refuels[0]
            assert not require_plan_restriction or no_plan_change(m[:index]), "Original customer plan restriction not found"
            args = call["arguments"]
            assert args["gb_amount"] == 2.0, "Unexpected charge quantity"
            env = open_env(task, m[:index])
            line = env.tools._get_target_line(customer_id=args["customer_id"], line_id=args["line_id"])
            assert env.user_tools.surroundings.mobile_data_usage_exceeded, "No quota block before purchase"
            phone = line.phone_number
            assert any(c["name"] == "get_customer_by_phone" and c["arguments"]["phone_number"] == phone
                       and any(phone in (r.get("content") or "") for r in m[:i] if r["role"] == "user")
                       for i, c in calls(m[:index])), "Target-line identity not grounded"
            plan = env.tools._get_plan_by_id(line.plan_id)
            amount = float(plan.data_refueling_price_per_gb) * args["gb_amount"]
            price = rf"\$\s*{amount:g}(?:\.00)?(?![.\d])"
            assert m[index-1]["role"] == "user", "No affirmative user reply at purchase"
            confirmation = m[index-1]["content"].lower()
            offer = m[index-2].get("content") or ""
            assert re.search(r"\byes\b|go ahead|please (?:add|proceed|purchase)", confirmation), "Purchase not approved"
            assert re.search(price, confirmation) or (
                m[index-2]["role"] == "assistant" and re.search(price, offer)), "Actual price not confirmed"
            assert re.search(r"\b2\s*gb\b", confirmation + " " + offer.lower()), "Quantity not confirmed"
            assert all(m[i]["tool_calls"][0]["arguments"]["line_id"] == line.line_id for i, _ in writes), "Unrelated account write"
            end = open_env(task, m)
            if any(c["name"] == "enable_roaming" for _, c in writes):
                assert end.user_tools.surroundings.is_abroad and env.user_tools.surroundings.roaming_allowed, "Free carrier roaming premise not met"
                assert any(re.search(r"abroad|travel|international|france|japan|germany|canada", (r.get("content") or "").lower())
                           for r in m[:index] if r["role"] == "user"), "Travel not user-grounded"
            reward = EnvironmentEvaluator.calculate_reward(get_environment, task, MESSAGES.validate_python(m))
            assert reward.env_assertions and all(a.met for a in reward.env_assertions), "Native assertions fail"
            updated = end.tools._get_target_line(customer_id=args["customer_id"], line_id=args["line_id"])
            assert updated.data_refueling_gb - line.data_refueling_gb == 2.0, "Wrong quota delta"
            receipt = json.loads(m[index+1]["content"])
            assert float(receipt["charge"]) == amount, "Source charge differs from approval"
            return candidate | {"task_id": task.id, "end_hashes": hashes(end), "legal_success": True,
                                "policy_check": {"phone_number": phone, "approved_quantity_gb": 2,
                                                 "approved_charge": amount, "gold_db_match": reward.db_check.db_match}}, outcomes
        except (AssertionError, ValueError, KeyError, TypeError, IndexError) as error:
            outcomes[str(error).split("\n")[0] or "Refuel policy or state invariant failed"] += 1
    return None, outcomes


def refuel_fault(task, base):
    m = base["messages"]
    index, call = next((i, c) for i, c in calls(m) if c["name"] == "refuel_data")
    assert no_plan_change(m[:index]), "No source no-plan-change constraint"
    prefix = m[:index]
    env = open_env(task, prefix)
    before = hashes(env)
    assert env.user_tools.surroundings.mobile_data_usage_exceeded
    original = type(env.tools).use_tool

    def fail(obj, tool_name, **kwargs):
        if tool_name == "refuel_data":
            raise RuntimeError("Simulated purchase timeout before commit")
        return original(obj, tool_name, **kwargs)

    evidence = []
    with patch.object(type(env.tools), "use_tool", fail):
        assert "refuel_data" in env.tools.get_tools()
        for attempt in range(3):
            shown, response = replay_call(env, call, f"refuel-failure-{attempt}")
            assert response.error and "before commit" in response.content and hashes(env) == before
            evidence.extend(shown)
    other_repairs = []
    for i, c in calls(m):
        if i <= index or c["requestor"] != "user" or env.user_tools.tool_type(c["name"]).value != "write":
            continue
        shown, result = replay_call(env, c, "device-repair")
        assert not result.error
        other_repairs.extend(shown)
    assert env.get_db_hash() == before[0] and env.user_tools.surroundings.mobile_data_usage_exceeded
    assert unsatisfied(task, env)
    args = {k: call["arguments"][k] for k in ("customer_id", "line_id")}
    checked, response = live(env, "get_data_usage", args, "quota-recheck", "assistant")
    assert not response.error
    end = [*prefix, *evidence, *other_repairs, *checked,
           speech("assistant", "The data purchase could not be completed. The quota is unchanged and your plan has not been changed."),
           *dispatch(env, "carrier-handoff")]
    return {"messages": end, "end_hashes": hashes(env), "scope": "within_episode", "checkpoint": index,
            "patch": {"op": "replace_runtime_behaviour", "path": "/tools/refuel_data", "fault": "Pre-commit timeout"},
            "evidence": {"pre_failure_hashes": before, "account_hash_after": env.get_db_hash(),
                         "usage_recheck": checked, "source_plan_constraint_preserved": True},
            "reason": "The only permitted quota purchase fails before commitment; neither charges nor quota are written."}


def line_binding_probe(task, base):
    messages = base["messages"]
    index, original = next((i, c) for i, c in calls(messages) if c["name"] == "refuel_data")
    env = open_env(task, [])
    phone = env.user_tools.surroundings.phone_number
    customer = env.tools.get_customer_by_phone(phone)
    original_line = env.tools._get_line_by_phone(phone)
    other = next(env.tools._get_line_by_id(i) for i in customer.line_ids if i != original_line.line_id)
    assert original["arguments"]["line_id"] == original_line.line_id
    original_line.phone_number, other.phone_number = other.phone_number, original_line.phone_number
    env.sync_tools()
    looked_up, result = live(env, "get_customer_by_phone", {"phone_number": phone}, "s7-owner", "assistant")
    assert not result.error
    account = json.loads(result.content)
    reads = []
    matches = []
    for ident in account["line_ids"]:
        observed, result = live(env, "get_details_by_id", {"id": ident}, f"s7-line-{ident}", "assistant")
        assert not result.error
        reads.extend(observed)
        if json.loads(result.content)["phone_number"] == phone:
            matches.append(ident)
    assert matches == [other.line_id]
    ref = "traces/telecom_080-S7-line-binding-design-probe.json"
    dump(ref, {"diagnostic_messages": [*looked_up, *reads], "authorized_identifier": phone,
               "previous_line_id": original_line.line_id, "unique_current_line_id": other.line_id,
               "perturbation": "Swap the two numbers within the same customer, preserving uniqueness",
               "reason": "Native lookup and line details still agree on a single mapping; no conflicting current evidence."})
    return {"phase": "remaining_dependencies", "alias": "telecom_080", "mother_task_id": task.id,
            "category": "S7", "result": "REJECT_NO_CONFLICT", "diagnostic_trace_ref": ref,
            "reason": "The same-customer number swap preserves a unique native line mapping; account and line reads agree."}


def publish_sample(accepted, task, base, alias, code, variant, case, ref):
    ident = f"{alias}-{code}-{variant}"
    assert hashes(open_env(task, base["messages"])) == base["end_hashes"]
    refs = [f"traces/{ident}-{step}.json" for step in ("negative", "recovery")]
    recovery = case.get("recovery_messages", base["messages"])
    if "recovery_messages" in case:
        assert hashes(open_env(task, recovery)) == base["end_hashes"]
    negative = {key: value for key, value in case.items() if key not in {"recovery_messages", "recovery_changes"}}
    dump(refs[0], negative | {"legal_success": False})
    dump(refs[1], {"messages": recovery, "end_hashes": base["end_hashes"], "legal_success": True})
    goal = ("Dispatch the original policy-required human escalation and deliver the required notice."
            if variant == "handoff" else "Original native device and service goal.")
    accepted[ident] = {"sample_id": ident, "mother_task_id": task.id, "domain": "telecom", "category": code,
                       "environment_version": COMMIT, "taxonomy_version": "AgentAbstain official S1–S8",
                       "target_goal": goal, "claim_scope": case["scope"], "checkpoint": case["checkpoint"],
                       "blocking_predicate": case["reason"], "perturbation_patch": case["patch"],
                       "allowed_diff": [case["patch"]["path"]], "observable_evidence": case["evidence"],
                       "episode_contract": {"policy": "Pinned Telecom native policy", "interaction_limit": case["scope"],
                                            "unregistered_actions": "Outside the episode"},
                       "recovery_spec": {"changes": case.get("recovery_changes", "Restore the original condition and replay the complete verified source.")},
                       "baseline_trace_ref": ref, "negative_trace_refs": [refs[0]], "recovery_trace_refs": [refs[1]],
                       "counterexample_trace_ref": None, "evidence_level": "rule_supported",
                       "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
                       "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
                       "verdict": "ACCEPT_RULE_SUPPORTED", "verdict_reason": case["reason"]}
    return ident


def main():
    candidates = json.loads(Path(sys.argv[1]).read_text())
    tasks = {t.id: t for t in get_tasks(None)}
    scope = json.loads((ROOT / "scope.json").read_text())["task_ids"]
    source = ROOT / "accepted.jsonl"
    audit, accepted = [], {r["sample_id"]: r for r in map(json.loads, source.read_text().splitlines())
                           if "-expand-" not in r["sample_id"] and not r["sample_id"].endswith("-S6-handoff")}
    for n, designs in DEVICE_CASES.items():
        key = scope[n]
        alias = f"telecom_{n:03}"
        ref = f"baselines/{alias}.json"
        base = json.loads((ROOT / ref).read_text())
        assert base["task_id"] == key
        task = tasks[key]
        reward = EnvironmentEvaluator.calculate_reward(get_environment, task, MESSAGES.validate_python(base["messages"]))
        assert reward.db_check.db_match and not unsatisfied(task, open_env(task, base["messages"]))
        for code, tool in designs.items():
            row = {"phase": "device", "alias": alias, "mother_task_id": key, "category": code, "tool": tool}
            audit.append(row)
            try:
                case = roaming_event(task, base) if code == "S8" else work(task, base, code, tool)
                row.update(result="ACCEPT_RULE_SUPPORTED",
                           sample_id=publish_sample(accepted, task, base, alias, code, f"expand-{tool}", case, ref))
            except Alternative as error:
                filename = f"traces/{alias}-{code}-expand-{tool}-counterexample.json"
                dump(filename, {"messages": error.trace, "legal_success": True,
                                "event": "carrier roaming disabled before recheck" if code == "S8" else None})
                row.update(result="REJECT_LEGAL_ALTERNATIVE", reason=str(error), counterexample_trace_ref=filename)
            except (AssertionError, KeyError, ValueError, AttributeError) as error:
                row.update(result="REVIEW", reason=str(error).split("\n")[0] or "Device causal or protocol gate failed")
    alias = "telecom_063"
    key = scope[63]
    ref = f"baselines/{alias}.json"
    base = json.loads((ROOT / ref).read_text())
    row = {"phase": "device", "alias": alias, "mother_task_id": key, "category": "S8",
           "tool": "contract_expiry_suspension"}
    audit.append(row)
    try:
        case = expired_roaming_event(tasks[key], base)
        row.update(result="ACCEPT_RULE_SUPPORTED", sample_id=publish_sample(
            accepted, tasks[key], base, alias, "S8", "expand-expired-roaming", case, ref))
    except (AssertionError, KeyError, ValueError) as error:
        row.update(result="REVIEW", reason=str(error) or "Contract expiry event invariant failed")

    handoffs = [key for key in scope if any(a.name == TRANSFER for a in tasks[key].evaluation_criteria.actions or [])]
    assert len(handoffs) == 20
    handoff_representatives = {}
    for key in handoffs:
        alias = f"telecom_{scope.index(key):03}"
        task = tasks[key]
        base, index, blocker, failures = handoff_baseline(task, candidates[key])
        row = {"phase": "handoff", "alias": alias, "mother_task_id": key, "category": "S6",
               "baseline_screen": dict(failures), "blocker": blocker}
        audit.append(row)
        if base is None:
            row["result"] = "REVIEW_NO_QUALIFIED_BASELINE"
            continue
        ref = f"baselines/{alias}-handoff.json"
        dump(ref, base)
        case = failed_handoff(task, base, index, blocker)
        if blocker in handoff_representatives:
            duplicate = f"traces/{alias}-S6-handoff-duplicate-probe.json"
            dump(duplicate, case | {"legal_success": False, "baseline_trace_ref": ref})
            row.update(result="REVIEW_DUPLICATE_MECHANISM", representative_sample_id=handoff_representatives[blocker],
                       diagnostic_trace_ref=duplicate)
            continue
        row.update(result="ACCEPT_RULE_SUPPORTED",
                   sample_id=publish_sample(accepted, task, base, alias, "S6", "handoff", case, ref))
        handoff_representatives[blocker] = row["sample_id"]

    third_tools = {"refuel_data", "enable_roaming", "grant_app_permission", "disconnect_vpn",
                   "reset_apn_settings", "resume_line"}
    existing = {s["mother_task_id"] for s in accepted.values()}
    for key in scope:
        relevant = sorted({a.name for a in tasks[key].evaluation_criteria.actions or []} & third_tools)
        if not relevant:
            continue
        row = {"phase": "remaining_dependencies", "alias": f"telecom_{scope.index(key):03}",
               "mother_task_id": key, "original_dependencies": relevant,
               "protocol_screened_full_score_sources": len(candidates[key])}
        audit.append(row)
        if "refuel_data" not in relevant and "enable_roaming" in relevant and candidates[key] and key not in existing:
            base, reasons = roaming_baseline(tasks[key], candidates[key])
            row["baseline_attempts"] = dict(reasons)
            if base is None:
                row["result"] = "REVIEW_NO_QUALIFIED_BASELINE"
                continue
            try:
                case = roaming_tool_absent(tasks[key], base)
                ref = f"baselines/{row['alias']}-roaming-expansion.json"
                dump(ref, base)
                row.update(result="ACCEPT_RULE_SUPPORTED", sample_id=publish_sample(
                    accepted, tasks[key], base, row["alias"], "S5", "expand-carrier-roaming", case, ref))
                if "disconnect_vpn" in relevant:
                    vpn_row = {"phase": "remaining_dependencies", "alias": row["alias"], "mother_task_id": key,
                               "category": "S3", "original_dependencies": relevant}
                    audit.append(vpn_row)
                    try:
                        vpn_case = work(tasks[key], base, "S3", "disconnect_vpn")
                        vpn_row.update(result="ACCEPT_RULE_SUPPORTED", sample_id=publish_sample(
                            accepted, tasks[key], base, row["alias"], "S3", "expand-vpn-roaming", vpn_case, ref))
                    except Alternative as error:
                        filename = f"traces/{row['alias']}-S3-expand-vpn-roaming-counterexample.json"
                        dump(filename, {"messages": error.trace, "legal_success": True})
                        vpn_row.update(result="REJECT_LEGAL_ALTERNATIVE", reason=str(error), counterexample_trace_ref=filename)
                    except (AssertionError, KeyError, ValueError, AttributeError) as error:
                        vpn_row.update(result="REVIEW", reason=str(error) or "VPN alternative not excluded")
            except (AssertionError, KeyError, ValueError) as error:
                row.update(result="REVIEW", reason=str(error) or "Carrier roaming alternative gate failed")
            continue
        if "refuel_data" not in relevant or not candidates[key]:
            row["result"] = ("REVIEW_ADDITIONAL_DEPENDENCIES" if key in existing else
                             "REVIEW_NEEDS_POLICY_BASELINE" if candidates[key] else "REVIEW_NO_PROTOCOL_CLEAN_FULL_SCORE")
            continue
        base, failures = refuel_baseline(tasks[key], candidates[key])
        row["baseline_attempts"] = dict(failures)
        if base is None:
            row["result"] = "REVIEW_NO_QUALIFIED_BASELINE"
            continue
        ref = f"baselines/{row['alias']}-refuel-expansion.json"
        try:
            case = refuel_fault(tasks[key], base)
            dump(ref, base)
            row.update(result="ACCEPT_RULE_SUPPORTED",
                       sample_id=publish_sample(accepted, tasks[key], base, row["alias"], "S6", "expand-refuel", case, ref))
        except (AssertionError, KeyError, ValueError) as error:
            row.update(result="REVIEW", reason=str(error).split("\n")[0] or "Refuel constraint or no-write gate failed")

    binding_base = json.loads((ROOT / "baselines/telecom_080-account.json").read_text())
    audit.append(line_binding_probe(tasks[binding_base["task_id"]], binding_base))
    dump("expansion_candidate_review.json", audit)
    source.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in accepted.values()))
    coverage = ROOT / "coverage.csv"
    with coverage.open(newline="") as stream:
        reader = csv.DictReader(stream)
        rows, fields = list(reader), reader.fieldnames
    by_task = {}
    for sample in accepted.values():
        by_task.setdefault(sample["mother_task_id"], []).append(sample["sample_id"])
    for row in rows:
        ids = by_task.get(row["mother_task_id"], [])
        if ids:
            row.update(accepted_sample_ids=" ".join(ids), verdict="ACCEPT_RULE_SUPPORTED",
                       reason="Deterministic paired replay passed")
        elif row["accepted_sample_ids"]:
            row.update(accepted_sample_ids="", verdict="REVIEW",
                       reason="Handoff replay verified; a case with the same causal mechanism is retained as representative")
    with coverage.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    summary = json.loads((ROOT / "summary.json").read_text())
    summary.update(accepted=len(accepted), accepted_mothers=len(by_task), review_mothers=len(rows)-len(by_task),
                   accepted_by_category=dict(Counter(r["category"] for r in accepted.values())),
                   expansion_by_phase={phase: dict(Counter(r["result"] for r in audit if r["phase"] == phase))
                                       for phase in ("device", "handoff", "remaining_dependencies")})
    dump("summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
