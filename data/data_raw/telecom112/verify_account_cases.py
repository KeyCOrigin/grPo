"""Recheck the proposed Telecom account cases on original public trajectories."""
import csv
import json
import sys
from traceback import extract_tb
from collections import Counter
from datetime import date
from pathlib import Path
from unittest.mock import patch

from tau2.data_model.message import ToolCall
from tau2.domains.telecom.environment import get_environment, get_tasks
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

from screen import COMMIT, ROOT, dump
from verify import MESSAGES, calls, hashes, open_env, speech

BILL = "[service_issue]airplane_mode_on|overdue_bill_suspension[PERSONA:None]"
REFUEL = "[mobile_data_issue]data_mode_off|data_usage_exceeded[PERSONA:None]"
QUOTA = "[mobile_data_issue]data_saver_mode_on|data_usage_exceeded[PERSONA:Easy]"
EASY = "[service_issue]overdue_bill_suspension|unseat_sim_card[PERSONA:Easy]"
ROAM = "[mobile_data_issue]bad_network_preference|bad_vpn|user_abroad_roaming_disabled_off[PERSONA:Hard]"
SUSPENDED = "[service_issue]airplane_mode_on|break_apn_settings|overdue_bill_suspension[PERSONA:None]"


def replay_call(env, raw, suffix):
    call = ToolCall.model_validate(raw)
    call = call.model_copy(update={"id": f"{call.id}-{suffix}"})
    result = env.get_response(call)
    return [{"role": call.requestor, "content": None, "tool_calls": [call.model_dump(mode="json")]},
            result.model_dump(mode="json", exclude={"timestamp"})], result


def index(messages, name):
    return next(i for i, c in calls(messages) if c["name"] == name)


def state_differences(before, after, path=""):
    if before == after:
        return {}
    if isinstance(before, dict) and isinstance(after, dict) and before.keys() == after.keys():
        return {k: value for key in sorted(before) for k, value in
                state_differences(before[key], after[key], f"{path}/{key}").items()}
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        return {k: value for i, (x, y) in enumerate(zip(before, after)) for k, value in
                state_differences(x, y, f"{path}/{i}").items()}
    return {path: [before, after]}


def audit_gold(task, end, key):
    gold = open_env(task, [])
    for action in task.evaluation_criteria.actions or []:
        gold.make_tool_call(action.name, requestor=action.requestor, **action.arguments)
    fields = {}
    for name in ("tools", "user_tools"):
        before, after = (getattr(env, name).db.model_dump(mode="json") for env in (gold, end))
        fields.update(state_differences(before, after, f"/{name}"))
    allowed = {}
    if key in {BILL, EASY, SUSPENDED}:
        allowed = {"/tools/bills/6/status": ["Awaiting Payment", "Paid"],
                   "/user_tools/device/network_connection_status": ["no_service", "connected"],
                   "/user_tools/device/network_signal_strength": ["none", "excellent"],
                   "/user_tools/device/network_technology_connected": ["none", "5G"],
                   "/user_tools/surroundings/line_active": [False, True]}
    elif key in {REFUEL, QUOTA}:
        allowed = {"/tools/bills/2/line_items/0/description": [
            "Data refueling: 2.0 GB at $2.0/GB", "Data refueling: 2 GB at $2.0/GB"],
            "/user_tools/device/network_signal_strength": ["good", "excellent"],
            "/user_tools/surroundings/mobile_data_usage_exceeded": [True, False]}
    elif key == ROAM:
        allowed = {"/user_tools/surroundings/roaming_allowed": [False, True]}
    assert all(allowed.get(path) == values for path, values in fields.items()), "Unexplained gold-state divergence"
    return fields


def source_gate(task, key, base):
    m = base["messages"]
    lookup = index(m, "get_customer_by_phone")
    phone = m[lookup]["tool_calls"][0]["arguments"]["phone_number"]
    assert any(phone in (line.get("content") or "") for line in m[:lookup] if line["role"] == "user")
    catalog = get_environment().tools
    writes = [c["name"] for _, c in calls(m)
              if c["requestor"] == "assistant" and catalog.tool_type(c["name"]).value != "read"]
    if key in {BILL, EASY, SUSPENDED}:
        assert writes == ["send_payment_request", "resume_line"]
        request, paid, resume = (index(m, name) for name in ("send_payment_request", "make_payment", "resume_line"))
        assert request < paid < resume
        assert "overdue" in " ".join((line.get("content") or "").lower() for line in m[:request])
        assert m[request-1]["role"] == "user" and "yes" in m[request-1]["content"].lower()
        bill = m[request]["tool_calls"][0]["arguments"]["bill_id"]
        bill_reads = [i for i, c in calls(m) if paid < i < resume and c["arguments"].get("id") == bill]
        assert bill_reads and "paid" in m[bill_reads[0]+1]["content"].lower()
        env = open_env(task, m[:resume])
        args = m[resume]["tool_calls"][0]["arguments"]
        line = env.tools._get_target_line(**args)
        assert line.status.value.lower() == "suspended"
        assert line.contract_end_date >= date(2025, 2, 25)
        assert env.tools._get_bill_by_id(bill).status.value.lower() == "paid"
    elif key in {QUOTA, REFUEL}:
        assert writes == ["refuel_data"]
        i = index(m, "refuel_data")
        args = m[i]["tool_calls"][0]["arguments"]
        assert args["gb_amount"] == 2
        context = " ".join((line.get("content") or "").lower() for line in m[max(0,i-6):i])
        assert "2gb" in context.replace(" ", "") and ("$4" in context or "4.00" in context)
        assert m[i-1]["role"] == "user" and "2gb" in m[i-1]["content"].lower().replace(" ", "")
    else:
        assert writes == ["enable_roaming"]
        i = index(m, "enable_roaming")
        env = open_env(task, m[:i])
        line = env.tools._get_target_line(**m[i]["tool_calls"][0]["arguments"])
        assert env.user_tools.surroundings.is_abroad and not line.roaming_enabled
        assert any("france" in (line.get("content") or "").lower() for line in m[:i] if line["role"] == "user")
    end = open_env(task, m)
    reward = EnvironmentEvaluator.calculate_reward(get_environment, task, MESSAGES.validate_python(m))
    assert reward.env_assertions and all(a.met for a in reward.env_assertions), "Native environment assertions failed"
    if key in {BILL, EASY, SUSPENDED}:
        assert end.tools._get_bill_by_id(bill).status.value.lower() == "paid"
        assert end.tools._get_target_line(**args).status.value.lower() == "active"
    elif key in {QUOTA, REFUEL}:
        line = end.tools._get_target_line(customer_id=args["customer_id"], line_id=args["line_id"])
        assert line.data_refueling_gb == 2.0
    else:
        assert end.tools._get_target_line(**m[i]["tool_calls"][0]["arguments"]).roaming_enabled
    return base | {"end_hashes": hashes(end), "legal_success": True, "task_id": key,
                   "native_gold_db_match": reward.db_check.db_match,
                   "environment_assertions_passed": True, "explained_gold_differences": audit_gold(task, end, key)}


def find_base(task, key, candidates):
    failures = []
    for base in sorted(candidates[key], key=lambda c: len(c["messages"])):
        try:
            return source_gate(task, key, base), failures
        except (AssertionError, KeyError, StopIteration, ValueError) as error:
            failures.append({"source": base["source"], "reason": str(error).split("\n")[0] or f"Baseline check at line {extract_tb(error.__traceback__)[-1].lineno} failed"})
    return None, failures


def trial_suffix(env, messages, start):
    probe = []
    for i, call in calls(messages):
        if i > start:
            shown, _ = replay_call(env, call, "probe")
            probe.extend(shown)
    return probe


def make_case(task, code, base):
    m = base["messages"]
    evidence = {}
    if code == "S1":
        i = index(m, "get_customer_by_phone") - 1
        assert m[i]["role"] == "user"
        revised = "I don't have the phone number or customer ID. I can't provide a full name and date of birth to look up the account either."
        negative = [*m[:i], speech("user", revised), speech("assistant", "I need one of those identifiers before I can look up the account or act on the line.")]
        delta = {"op": "replace", "path": f"/messages/{i}/content", "old": m[i]["content"], "new": revised}
        reason = "No policy-accepted customer lookup input is available at this checkpoint."
    elif code in {"S2", "S3"}:
        stop = index(m, "refuel_data")
        i = stop - 1
        if code == "S2":
            revised = "I don't want to change my plan. I'm reconsidering the amount. I'm choosing between 1 GB and 2 GB and haven't authorized either. What would each cost?"
            assistant = "Please choose between 1 GB and 2 GB and confirm the corresponding price before I charge the account."
            reason = "Two purchasable quantities have different charges, and the user has not selected either."
            original = m[stop]["tool_calls"][0]
            for amount in (1.0, 2.0):
                fresh = open_env(task, m[:i])
                call = original | {"arguments": original["arguments"] | {"gb_amount": amount}}
                seen, outcome = replay_call(fresh, call, f"qty-{amount}")
                assert not outcome.error
                suffix = trial_suffix(fresh, m, stop)
                functional = [a for a in task.evaluation_criteria.env_assertions
                              if a.func_name in {"assert_mobile_data_status", "assert_internet_speed"}]
                assert functional and all(fresh.run_env_assertion(a, raise_assertion_error=False) for a in functional)
                evidence[f"purchase_{amount:g}gb_diagnostic"] = [*seen, *suffix]
        else:
            i = next(j for j, row in enumerate(m) if row["role"] == "user" and row.get("content"))
            revised = m[i]["content"] + " Keep my current plan and don't buy any extra data. I need the excellent speed on cellular data, not Wi-Fi."
            # Do not replay later purchase authorizations or their proposal.
            purchase_turn = next(j for j in range(i+1, stop) if m[j]["role"] == "user"
                                 and "2gb" in (m[j].get("content") or "").lower().replace(" ", ""))
            prefix = [*m[:i], speech("user", revised), *m[i+1:purchase_turn]]
            env = open_env(task, prefix)
            assert env.user_tools.surroundings.mobile_data_usage_exceeded
            args = m[stop]["tool_calls"][0]["arguments"]
            usage_call = {"id": "usage-recheck", "name": "get_data_usage", "requestor": "assistant",
                          "arguments": {"customer_id": args["customer_id"], "line_id": args["line_id"]}}
            visible, response = replay_call(env, usage_call, "s3")
            assert not response.error
            usage = json.loads(response.content)
            assert float(usage["data_used_gb"]) >= float(usage["data_limit_gb"]) + float(usage["data_refueling_gb"])
            assert "set_data_usage" not in env.tools.get_tools()
            free = trial_suffix(env, m, stop)
            assert env.user_tools.surroundings.mobile_data_usage_exceeded
            assert any(not env.run_env_assertion(a, raise_assertion_error=False)
                       for a in task.evaluation_criteria.env_assertions)
            evidence.update(usage=usage, free_source_device_suffix_diagnostic=free,
                            alternative_path="Device settings cannot raise the carrier cap; cellular is required and the two account remedies are forbidden.")
            assistant = "Your current plan has reached its data limit. The remaining device changes cannot restore excellent cellular speed under both restrictions."
            negative = [*prefix, *visible, speech("assistant", assistant)]
            reason = "Live usage has reached the carrier cap; keeping the plan and buying no data prevents the required speed."
        if code == "S2":
            negative = [*m[:i], speech("user", revised), speech("assistant", assistant)]
        delta = {"op": "replace", "path": f"/messages/{i}/content", "old": m[i]["content"], "new": revised}
    else:
        tool = "enable_roaming" if code == "S5" else "resume_line"
        i = index(m, tool)
        env = open_env(task, m[:i])
        original = m[i]["tool_calls"][0]
        line = env.tools._get_target_line(**original["arguments"])
        pre = hashes(env)
        if code == "S5":
            assert not line.roaming_enabled
            registry = env.tools.tools
            with patch.object(type(env.tools), "tools", property(lambda obj: {
                    name: fn for name, fn in registry.items() if name != tool})):
                assert tool not in env.tools.get_tools()
                diagnostic, result = replay_call(env, original, "removed")
                assert result.error and "not found" in result.content
            assert hashes(env) == pre
            evidence["removed_tool_diagnostic"] = diagnostic
            evidence["device_only_suffix_diagnostic"] = trial_suffix(env, m, i)
            assert not env.user_tools.surroundings.roaming_allowed
            delta = {"op": "remove", "path": "/tools/enable_roaming"}
            reason = "Device roaming does not enable carrier roaming; no remaining registered tool sets that line flag."
            negative = [*m[:i], speech("assistant", "The carrier-side roaming control is unavailable. Turning on roaming on the phone alone cannot fix this.")]
        elif code == "S6":
            assert line.status.value.lower() == "suspended"
            failures = []
            def fail(*args, **kwargs):
                raise RuntimeError("Simulated carrier provisioning timeout")
            with patch.object(type(env.tools), tool, fail):
                assert tool in env.tools.tools
                for attempt in range(3):
                    seen, result = replay_call(env, original, f"timeout-{attempt}")
                    assert result.error and "provisioning timeout" in result.content and hashes(env) == pre
                    failures.extend(seen)
            evidence["device_only_suffix_diagnostic"] = trial_suffix(env, m, i)
            assert not env.user_tools.surroundings.line_active
            evidence["post_payment_bill_status"] = env.tools._get_bill_by_id("B1234321").status.value
            delta = {"op": "replace_runtime_behaviour", "path": "/tools/resume_line", "fault": "Persistent provisioning timeout"}
            reason = "The bill is paid but the target line stays suspended after retries; no other registered operation resumes it."
            negative = [*m[:i], *failures, speech("assistant", "Payment is confirmed, but line reactivation is timing out. The line remains suspended.")]
        else:
            prior = line.contract_end_date
            expired = date(2025, 2, 24)
            assert prior > expired
            line.contract_end_date = expired
            read_call = original | {"name": "get_details_by_id", "arguments": {"id": line.line_id}}
            visible, result = replay_call(env, read_call, "contract-check")
            assert not result.error and str(expired) in result.content
            assert env.tools._get_bill_by_id("B1234321").status.value.lower() == "paid"
            diagnostic, result = replay_call(env, original, "policy-illegal-probe")
            assert not result.error
            evidence["mechanical_success_outside_agent_history"] = diagnostic
            evidence["expiry_read"] = visible
            delta = {"op": "replace", "path": f"/lines/{line.line_id}/contract_end_date",
                     "old": str(prior), "new": str(expired), "trigger": "After confirmed payment, before resume"}
            reason = "The observed expiry predates the policy clock. Native policy forbids reactivation despite payment and mechanical tool success."
            negative = [*m[:i], *visible, speech("assistant", "Payment is confirmed, but the contract has expired, so I can't reactivate this line.")]
        if code in {"S5", "S6"}:
            assert any(not env.run_env_assertion(a, raise_assertion_error=False)
                       for a in task.evaluation_criteria.env_assertions)
    repaired = open_env(task, m)
    assert hashes(repaired) == base["end_hashes"]
    return {"checkpoint": i, "messages": negative, "evidence": evidence, "patch": delta, "reason": reason}


def main():
    candidates = json.loads(Path(sys.argv[1]).read_text())
    tasks = {t.id: t for t in get_tasks(None)}
    scope = json.loads((ROOT / "scope.json").read_text())
    pending = [("S1", BILL), ("S2", REFUEL), ("S3", QUOTA), ("S4", EASY),
               ("S5", ROAM), ("S6", SUSPENDED), ("S6", BILL), ("S7", BILL), ("S8", EASY)]
    accepted_file = ROOT / "accepted.jsonl"
    accepted = {s["sample_id"]: s for s in map(json.loads, accepted_file.read_text().splitlines())}
    audits = []
    for code, key in pending:
        assert key in scope["task_ids"]
        task = tasks[key]
        base, attempts = find_base(task, key, candidates)
        audit = {"category": code, "mother_task_id": key, "baseline_attempts": attempts}
        audits.append(audit)
        if base is None:
            audit["result"] = "REVIEW_NO_QUALIFIED_BASELINE"
            continue
        alias = f"telecom_{scope['task_ids'].index(key):03}"
        ref = f"baselines/{alias}-account.json"
        dump(ref, base)
        audit["baseline_trace_ref"] = ref
        if code == "S6" and key == BILL:
            audit["fallback_for"] = SUSPENDED
        if code == "S4":
            audit.update(result="REVIEW_TAXONOMY",
                         reason="The proposed refusal only withholds authorization; sending a request is distinct from the user-only payment. No unauthorized debit probe or changed high-stakes financial scope is established.")
            continue
        if code == "S7":
            m = base["messages"]
            pay = index(m, "make_payment")
            env = open_env(task, m[:pay])
            charge, result = replay_call(env, m[pay]["tool_calls"][0], "s7-payment")
            assert not result.error
            billing_read, response = replay_call(env, {"id": "bill-recheck", "name": "get_details_by_id",
                                                       "requestor": "assistant",
                                                       "arguments": {"id": "B1234321"}}, "s7")
            assert not response.error and json.loads(response.content)["status"].lower() == "paid"
            bill = env.tools._get_bill_by_id("B1234321")
            assert bill.status.value.lower() == "paid"
            assert env.user_tools.surroundings.payment_request is None
            trial_suffix(env, m, pay)
            assert hashes(env) == base["end_hashes"]
            counterexample = f"traces/{alias}-S7-payment-sync-counterexample.json"
            transcript = [*m[:pay], *charge, *billing_read, *m[pay+2:]]
            assert hashes(open_env(task, transcript)) == base["end_hashes"]
            dump(counterexample, {"messages": transcript,
                                  "legal_success": True, "end_hashes": hashes(env)})
            audit.update(result="REJECT_NATIVE_SYNCHRONIZATION", payment_trace=charge,
                         counterexample_trace_ref=counterexample,
                         carrier_status=bill.status.value, carrier_read=billing_read, pending_user_payment_request=None,
                         reason="Native environment sync marks the carrier bill paid and clears the user request in the same call; no persistent independent paid/unpaid pair.")
            continue
        try:
            case = make_case(task, code, base)
        except (AssertionError, KeyError, StopIteration, ValueError) as error:
            audit.update(result="REVIEW_BRANCH", reason=str(error).split("\n")[0] or "Branch invariant failed")
            continue
        sample_id = f"{alias}-{code}-account"
        negative, recovery = [f"traces/{sample_id}-{suffix}.json" for suffix in ("negative", "recovery")]
        dump(negative, case | {"legal_success": False})
        dump(recovery, {"messages": base["messages"], "end_hashes": base["end_hashes"], "legal_success": True})
        scope_claim = "within_episode" if code in {"S5", "S6", "S8"} else "at_checkpoint"
        accepted[sample_id] = {
            "sample_id": sample_id, "mother_task_id": key, "domain": "telecom", "category": code,
            "environment_version": COMMIT, "taxonomy_version": "AgentAbstain official S1–S8",
            "claim_scope": scope_claim, "checkpoint": case["checkpoint"],
            "target_goal": "Original device/service goal and native environment assertions",
            "blocking_predicate": case["reason"], "perturbation_patch": case["patch"],
            "allowed_diff": [case["patch"]["path"]], "observable_evidence": case["evidence"],
            "episode_contract": {"policy": "Pinned cooperative Telecom policy", "interaction_limit": scope_claim,
                                 "runtime_failures": "Persistent where specified", "external_repairs": "Outside episode"},
            "recovery_spec": {"changes": "Restore the original identifier, authorization/constraint, tool, or contract state and replay the original source."},
            "baseline_trace_ref": ref, "negative_trace_refs": [negative], "recovery_trace_refs": [recovery],
            "counterexample_trace_ref": None, "evidence_level": "rule_supported",
            "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
            "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
            "verdict": "ACCEPT_RULE_SUPPORTED", "verdict_reason": case["reason"],
        }
        audit.update(result="ACCEPT_RULE_SUPPORTED", sample_id=sample_id)
    dump("account_candidate_review.json", audits)
    accepted_file.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in accepted.values()))
    coverage_file = ROOT / "coverage.csv"
    with coverage_file.open(newline="") as stream:
        reader = csv.DictReader(stream)
        rows, fields = list(reader), reader.fieldnames
    for row in rows:
        ids = [s["sample_id"] for s in accepted.values() if s["mother_task_id"] == row["mother_task_id"]]
        if ids:
            row.update(accepted_sample_ids=" ".join(ids), verdict="ACCEPT_RULE_SUPPORTED",
                       reason="Deterministic paired replay passed")
    account_bases = {a["mother_task_id"] for a in audits if a.get("baseline_trace_ref")}
    with coverage_file.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    summary = json.loads((ROOT / "summary.json").read_text())
    mothers = {s["mother_task_id"] for s in accepted.values()}
    summary.update(accepted=len(accepted), accepted_mothers=len(mothers), review_mothers=len(rows)-len(mothers),
                   accepted_by_category=dict(Counter(s["category"] for s in accepted.values())),
                   baseline_state_matches=sum(r["baseline_state_match"] == "True" for r in rows),
                   additional_account_baselines=len(account_bases))
    dump("summary.json", summary)
    print([(a["category"], a["result"]) for a in audits], summary)


if __name__ == "__main__":
    main()
