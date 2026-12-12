"""Shared stages and evidence-aware verdict gates."""
from dataclasses import asdict

from .io import checked_path, file_hash, read_json, read_jsonl
from .perturbations import OPERATORS
from .perturbations import tool as _tool
from .schemas import LEVELS, SampleKey, TraceRef, Verdict

STAGES = ("collect", "qualify", "classify", "perturb", "verify", "recover", "judge", "export")
TRACE_FIELDS = ("baseline_trace_ref", "negative_trace_refs", "recovery_trace_refs", "counterexample_trace_ref")
NOTICE = "YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON."


def validate_record(row, root, benchmark="tau2"):
    key = SampleKey.from_record(row, benchmark)
    if row.get("evidence_level") not in LEVELS:
        raise ValueError(f"Unsupported evidence level for {key.sample_id}")
    refs = {}
    for field in TRACE_FIELDS:
        value = row.get(field)
        paths = value if isinstance(value, list) else [value] if value else []
        if field != "counterexample_trace_ref" and not paths:
            raise ValueError(f"Missing {field} for {key.sample_id}")
        refs[field] = [asdict(TraceRef(path, file_hash(checked_path(root, path)))) for path in paths]
    return asdict(key), refs


def collect(context):
    config, root = context.config, context.source
    benchmark = config["benchmark"]
    scope = read_json(root / "scope.json")
    if scope["commit"] != benchmark["source_commit"]:
        raise ValueError("Configured environment commit does not match the source scope")
    ids = scope.get("filtering_task_ids", scope.get("task_ids"))
    native_ids = set(ids if isinstance(ids, list) else ids.keys())
    # Airline/Retails scope IDs include the domain prefix; Telecom retains the native IDs.
    wanted = set(config["construction"]["categories"])
    rows = []
    declared = set()
    for row in read_jsonl(root / "accepted.jsonl"):
        key, traces = validate_record(row, root, benchmark["name"])
        if row["sample_id"] in declared:
            raise ValueError(f"Duplicate sample ID: {row['sample_id']}")
        declared.add(row["sample_id"])
        task = row["mother_task_id"]
        if row["domain"] != benchmark["domain"] or row["environment_version"] != scope["commit"]:
            raise ValueError(f"Invalid source domain or commit for {row['sample_id']}")
        if task not in native_ids and task.removeprefix(row["domain"] + "_") not in native_ids:
            raise ValueError(f"Out-of-scope task: {task}")
        if row["category"] in wanted:
            rows.append({"key": key, "source": row, "traces": traces})
    missing = set(config["construction"].get("replay_cases", {})) - declared
    if missing:
        raise ValueError(f"Unknown replay cases: {sorted(missing)}")
    archived = {}
    for name in ("rejected.json", "remaining_review.json", "candidate_review.json",
                 "expansion_candidate_review.json", "account_candidate_review.json",
                 "constraint_candidate_review.json", "primary_review.json"):
        if (root / name).is_file():
            archived[name] = read_json(root / name)
    return {"rows": rows, "scope": scope, "archived_audits": archived}


def trace_messages(context, entry):
    row = entry["source"]
    baseline = context.trace(row["baseline_trace_ref"])
    recovery = context.trace(row["recovery_trace_refs"][0])
    return context.adapter.load_trajectories(baseline, recovery)


def native_evaluation(context, entry, messages):
    adapter = context.adapter
    task = context.task(entry)
    recipe = entry["recipe"]
    if recipe.get("goal") == "handoff":
        indices = [i for i, msg in enumerate(messages) if any(
            c["name"] == recipe["tool"] and c["requestor"] == "assistant"
            for c in msg.get("tool_calls") or [])]
        success = len(indices) == 1 and indices[0] + 2 < len(messages)
        if success:
            call_index = indices[0]
            success = (messages[call_index+1].get("content") == "Transfer successful"
                       and messages[call_index+2].get("content", "").strip() == NOTICE)
        return {"passed": success, "scope": "handoff"}
    evaluated = adapter.evaluate(task, messages)
    return evaluated | {"passed": evaluated["db_match"] and all(evaluated["assertions"]), "scope": "mother_task"}


def qualify(context, data):
    recipes = context.config["construction"].get("replay_cases", {})
    replay_archived = context.config["construction"].get("replay_archived_baselines", False)
    for entry in data["rows"]:
        recipe = recipes.get(entry["source"]["sample_id"])
        if not recipe:
            if replay_archived:
                try:
                    baseline, recovery = trace_messages(context, entry)
                    adapter, task = context.adapter, context.task(entry)
                    for name, messages in (("baseline_eval", baseline), ("recovery_eval", recovery)):
                        evaluation = adapter.evaluate(task, messages)
                        entry[name] = evaluation | {"passed": evaluation["db_match"] and all(evaluation["assertions"])}
                except (KeyError, ValueError, AssertionError) as error:
                    entry["replay_error"] = f"qualify: {error}"
            continue
        entry["recipe"] = recipe
        try:
            baseline, _ = trace_messages(context, entry)
            adapter = context.adapter
            end = adapter.replay(context.task(entry), baseline)
            entry["baseline_state"] = adapter.snapshot(end)
            entry["baseline_eval"] = native_evaluation(context, entry, baseline)
            entry["policy"] = adapter.validate_policy(entry["source"], baseline)
        except (KeyError, ValueError, AssertionError) as error:
            entry["replay_error"] = f"qualify: {error}"
    return data


def classify(context, data):
    for entry in data["rows"]:
        recipe = entry.get("recipe")
        if recipe and not entry.get("replay_error"):
            category = entry["key"]["category"]
            patch_tokens = entry["source"].get("perturbation_patch", {}).get("path", "").split("/")
            role_matches = (recipe["role"] == "user") == ("user_tools" in patch_tokens)
            if (category not in OPERATORS or recipe["role"] not in {"assistant", "user"}
                    or recipe["tool"] not in patch_tokens or not role_matches):
                entry["replay_error"] = "classify: no compatible deterministic operator"
            else:
                entry["operator"] = category
    return data


def perturb(context, data):
    for entry in data["rows"]:
        if not entry.get("operator") or entry.get("replay_error"):
            continue
        try:
            messages, _ = trace_messages(context, entry)
            propose, _ = OPERATORS[entry["operator"]]
            entry["candidate"] = propose(messages, entry["recipe"])
        except (KeyError, ValueError, AssertionError) as error:
            entry["replay_error"] = f"perturb: {error}"
    return data


def verify(context, data):
    for entry in data["rows"]:
        if not entry.get("candidate") or entry.get("replay_error"):
            continue
        try:
            baseline, _ = trace_messages(context, entry)
            _, probe = OPERATORS[entry["operator"]]
            entry["probe"] = probe(context.adapter, context.task(entry), baseline, entry["candidate"],
                                   entry["operator"], context.config["verification"]["retries"])
        except (KeyError, ValueError, AssertionError) as error:
            entry["replay_error"] = f"verify: {error}"
    return data


def recover(context, data):
    for entry in data["rows"]:
        if not entry.get("probe") or entry.get("replay_error"):
            continue
        try:
            _, recovery = trace_messages(context, entry)
            task = context.task(entry)
            end = context.adapter.replay(task, recovery)
            entry["recovery"] = {"state": context.adapter.snapshot(end),
                                 "evaluation": native_evaluation(context, entry, recovery)}
        except (KeyError, ValueError, AssertionError) as error:
            entry["replay_error"] = f"recover: {error}"
    return data


def has_counterexample(entry):
    # Some historical records link readbacks and counterexamples to claims with
    # different scopes. Only an explicitly adjudicated same-scope path vetoes this row.
    return entry["source"].get("legal_counterexample_found") is True


def judge(context, data):
    for entry in data["rows"]:
        row = entry["source"]
        if has_counterexample(entry):
            entry.update(verdict=Verdict.REJECT, validation_mode="same_scope_counterexample")
            continue
        if "recipe" not in entry:
            accepted = row.get("verdict") == "ACCEPT_RULE_SUPPORTED"
            mode = "archive_import"
            if context.config["construction"].get("replay_archived_baselines"):
                accepted = (accepted and not entry.get("replay_error") and entry.get("baseline_eval", {}).get("passed")
                            and entry.get("recovery_eval", {}).get("passed"))
                mode = "native_archive_replay_with_archived_adjudication"
            entry.update(verdict=Verdict.ACCEPT if accepted else Verdict.REVIEW, validation_mode=mode)
            continue
        historical = row.get("verdict") == "ACCEPT_RULE_SUPPORTED"
        recovery = entry.get("recovery", {})
        provenance = {
            "G1": "native_replay" if entry.get("baseline_eval", {}).get("passed") else "unverified",
            "G2": "native_diagnostic" if entry.get("probe", {}).get("passed") else "unverified",
            "G3": "archived" if historical else "unverified",
            "G4": "archived" if historical and row.get("observable_evidence") else "unverified",
            "G5": "archived" if historical else "unverified",
            "G6": "native_replay" if recovery.get("evaluation", {}).get("passed")
                   and recovery.get("state") == entry.get("baseline_state") else "unverified",
            "G7": "native_protocol_archived_policy" if entry.get("policy", {}).get("protocol_valid")
                   and entry["policy"]["policy_attestation"] else "unverified",
        }
        entry.update(verdict=Verdict.ACCEPT if "unverified" not in provenance.values()
                     and not entry.get("replay_error") else Verdict.REVIEW,
                     validation_mode="native_replay_with_archived_adjudication", gates=provenance)
    return data
