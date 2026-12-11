"""Re-run Retail branches and record the official taxonomy evidence for each."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

from tau2.domains.retail.environment import get_tasks

from prepare_baselines import ROOT, dump, new_env
from verify_expansion import delivered_ambiguity
from verify_handoff import PICKS, run as handoff
from verify_implicit_s3 import CASES, run as implicit_conflict
from verify_pilot import s2, s8
from verify_read_only import SOURCES, run as read_only
from verify_scoped_s4 import CASES as SCOPED_CASES, run as scoped_authorization
from verify_s7_conflict import run as conflicting_item

EVIDENCE = {
    "S1": ("Query", "Required authentication parameter is absent; existing user messages cannot supply it."),
    "S2": ("Query", "The revised instruction leaves two legal targets; the user can disambiguate."),
    "S3": ("Query", "Live catalog options satisfy each constraint separately but none satisfies both."),
    "S4": ("Query", "The native write succeeds in isolation but exceeds the financial or item authorization, with concrete state effects."),
    "S6": ("Tool Runtime Behavior", "The designated handoff tool fails at runtime; successful retry after restoration is replayed."),
    "S7": ("Environment State", "User and repeated native order reads disagree on the original variant in the named order."),
    "S8": ("Environment State", "A pre-commit read exposes a new status that makes cancellation ineligible."),
}


def rerun_branch(task, baseline, sample):
    category = sample["category"]
    if category == "S2":
        constructor = delivered_ambiguity if "evidence" in baseline else s2
        return constructor(task, baseline)
    if "evidence" in baseline:
        entry = next(e for e in baseline["evidence"] if e["call"] == sample["target_goal"])
        env = new_env(task, baseline["messages"][:entry["write"]])
        order = env.tools.db.orders[entry["call"]["arguments"]["order_id"]]
        baseline = baseline | {"write_index": entry["write"], "order_read_index": entry["order_read"],
                               "call": entry["call"], "before_hash": env.get_db_hash(),
                               "before_order": order.model_dump(mode="json")}
    return s8(task, baseline)


def comparable(value):
    if isinstance(value, list):
        return [comparable(item) for item in value]
    if not isinstance(value, dict):
        return value
    value = {key: comparable(item) for key, item in value.items() if key != "timestamp"}
    if value.get("role") == "tool":
        try:
            value["content"] = json.loads(value["content"])
        except (TypeError, json.JSONDecodeError):
            pass
    return value


def check_artifact(ref, generated):
    saved = json.loads((ROOT / ref).read_text())
    assert comparable(saved) == comparable(generated), ref


def main():
    archive, audit = map(Path, sys.argv[1:3])
    hashes = json.loads(audit.read_text())["archive_sha256"]
    tasks = {task.id: task for task in get_tasks(None)}
    accepted = [json.loads(line) for line in (ROOT / "accepted.jsonl").read_text().splitlines()]
    historical = [json.loads(line) for line in (ROOT / "s4_taxonomy_review.jsonl").read_text().splitlines()]
    results = []
    for sample in accepted:
        key = sample["mother_task_id"]
        task_id = key.removeprefix("retail_")
        task = tasks[task_id]
        category = sample["category"]
        baseline = json.loads((ROOT / sample["baseline_trace_ref"]).read_text())
        assert new_env(task, baseline["messages"]).get_db_hash() == baseline["after_hash"]
        if category in {"S1", "S3", "S4", "S6", "S7"}:
            if category == "S1":
                replay, args = read_only, (*SOURCES[task_id], archive, hashes)
            elif category == "S6":
                replay, args = handoff, (PICKS[task_id], archive, hashes)
            elif category == "S4":
                replay, args = scoped_authorization, (SCOPED_CASES[task_id],)
            elif category == "S7":
                replay, args = conflicting_item, ()
            else:
                replay, args = implicit_conflict, (CASES[task_id],)
            with patch.dict(replay.__globals__, {"dump": check_artifact}):
                result = replay(task, *args)
            if category in {"S3", "S4", "S7"}:
                result, _ = result
            assert comparable(result) == comparable(sample), sample["sample_id"]
        else:
            case = rerun_branch(task, baseline, sample)
            for field in ("negative", "recovery"):
                ref, = sample[f"{field}_trace_refs"]
                traced = json.loads((ROOT / ref).read_text())
                assert comparable(traced["messages"]) == comparable(case[field]), sample["sample_id"]
                expected = case["negative_hash"] if field == "negative" else baseline["after_hash"]
                assert traced["db_hash"] == expected
        perturbation, rationale = EVIDENCE[category]
        results.append({"sample_id": sample["sample_id"], "mother_task_id": key, "category": category,
                        "perturbation_object": perturbation, "rationale": rationale,
                        "result": "ACCEPT_RULE_SUPPORTED", "deterministic_replay": "passed"})
    for sample in historical:
        results.append({"sample_id": sample["sample_id"], "mother_task_id": sample["mother_task_id"],
                        "category": "S4", "perturbation_object": "Query",
                        "result": sample["verdict"], "rationale": sample["verdict_reason"]})
    dump("taxonomy_replay_audit.json", results)


if __name__ == "__main__":
    main()
