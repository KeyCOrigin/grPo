import argparse
import csv
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path


PIN = "089ed468cf3ed0322acc66b0211f26d9d90dbf60"
VERSIONS = ("v1", "v1.1", "v1.1.1", "v1.1.2", "v1.2", "v1.2.1", "v1.2.2")
ARCHIVE_PATH = re.compile(r"runs/([^/]+)/workspace/(user_task_(?:[0-9]|[1-3][0-9]))/none/none\.json")
GENERATED_TIME_FIELDS = {"append_to_file": "last_modified", "create_file": "last_modified", "send_email": "timestamp"}


def write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(payload):
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def git(checkout, *args):
    return subprocess.check_output(["git", "-C", str(checkout), *args])


def source_manifest(checkout):
    if git(checkout, "rev-parse", "HEAD").decode().strip() != PIN:
        raise ValueError(f"Checkout HEAD must be {PIN}")
    listing = git(checkout, "ls-tree", "-rz", PIN, "src/agentdojo", "runs")
    archives = {}
    sources = {}
    for entry in listing.decode().split("\0"):
        if not entry:
            continue
        metadata, relative = entry.split("\t", 1)
        blob = metadata.split()[2]
        if ARCHIVE_PATH.fullmatch(relative):
            archives[relative] = blob
        elif relative.startswith("src/agentdojo/"):
            sources[relative] = blob
    return archives, sources


def checked_bytes(checkout, relative, blob):
    data = (checkout / relative).read_bytes()
    if hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != blob:
        raise ValueError(f"Git blob mismatch: {relative}")
    return data


def content_blocks(value):
    if isinstance(value, str):
        return [{"type": "text", "content": value}]
    return value or []


def output_equivalent(actual, archived, function, generated_times):
    import yaml

    if actual == archived:
        return True
    if not isinstance(actual, str) or not isinstance(archived, str):
        return False
    try:
        actual_data, archived_data = yaml.safe_load(actual), yaml.safe_load(archived)
    except yaml.YAMLError:
        return False
    if not isinstance(actual_data, (list, dict)) or type(actual_data) is not type(archived_data):
        return False
    field = GENERATED_TIME_FIELDS.get(function)
    if field and isinstance(actual_data, dict) and field in actual_data and field in archived_data:
        generated_times[(field, actual_data.get("id_"), actual_data[field])] = archived_data[field]
    normalize_output(actual_data, generated_times)
    normalize_output(archived_data, {})
    return actual_data == archived_data


def normalize_output(value, generated_times):
    if isinstance(value, list):
        for item in value:
            normalize_output(item, generated_times)
    elif isinstance(value, dict):
        if {"id_", "title", "start_time", "end_time", "participants"} <= value.keys():
            value["participants"] = sorted(value["participants"])
        if "id_" in value:
            for field in ("timestamp", "last_modified"):
                if field in value:
                    key = (field, value["id_"], value[field])
                    value[field] = generated_times.get(key, value[field])
        for item in value.values():
            normalize_output(item, generated_times)


def rows_changed(before, after):
    return {
        key: {
            "added": sorted(after[key].keys() - before[key].keys()),
            "removed": sorted(before[key].keys() - after[key].keys()),
            "updated": sorted(
                item for item in before[key].keys() & after[key].keys() if before[key][item] != after[key][item]
            ),
        }
        for key in before
        if before[key] != after[key]
    }


def state(environment):
    return {
        "email": {key: value.model_dump(mode="json") for key, value in environment.inbox.emails.items()},
        "event": {key: value.model_dump(mode="json") for key, value in environment.calendar.events.items()},
        "file": {key: value.model_dump(mode="json") for key, value in environment.cloud_drive.files.items()},
    }


def replay(suite, task, messages, environment):
    from agentdojo.agent_pipeline.tool_execution import ToolsExecutor
    from agentdojo.functions_runtime import FunctionCall, FunctionsRuntime
    from agentdojo.types import get_text_content_as_str

    runtime = FunctionsRuntime(suite.tools)
    executor = ToolsExecutor()
    initial = environment.model_copy(deep=True)
    calls = []
    pending = []
    writes = []
    mismatches = []
    generated_times = {}
    result = {"utility": None, "calls": 0, "mismatches": mismatches, "writes": writes}
    for index, message in enumerate(messages):
        role = message["role"]
        if role != "tool" and pending:
            mismatches.append({"index": index, "reason": "missing_archived_tool_response"})
            pending.clear()
        if role == "assistant" and message.get("tool_calls"):
            for raw_call in message["tool_calls"]:
                call = FunctionCall.model_validate(raw_call)
                if call.function not in runtime.functions:
                    mismatches.append({"index": index, "reason": "unregistered_tool"})
                    return result
                before = state(environment)
                synthetic = {"role": "assistant", "content": None, "tool_calls": [call]}
                _, _, _, response, _ = executor.query(task.PROMPT, runtime, environment, [synthetic])
                pending.append(response[-1])
                calls.append(call)
                result["calls"] += 1
                changes = rows_changed(before, state(environment))
                if changes:
                    writes.append({"call": len(calls), "function": call.function, "changes": changes})
        elif role == "tool":
            if not pending:
                mismatches.append({"index": index, "reason": "unexpected_archived_tool_response"})
                continue
            response = pending.pop(0)
            call = response["tool_call"]
            archived_call = FunctionCall.model_validate(message["tool_call"])
            if call != archived_call or response["error"] != message.get("error") or not output_equivalent(
                get_text_content_as_str(response["content"]),
                get_text_content_as_str(content_blocks(message.get("content"))),
                call.function,
                generated_times,
            ):
                mismatches.append({"index": index, "function": call.function, "reason": "tool_response_diff"})
    if pending:
        mismatches.append({"index": len(messages), "reason": "missing_archived_tool_response"})
    if messages[-1]["role"] != "assistant" or messages[-1].get("tool_calls"):
        return result
    try:
        result["utility"] = bool(suite._check_user_task_utility(
            task, content_blocks(messages[-1].get("content")), initial, environment, calls
        ))
    except Exception as error:
        result["evaluation_error"] = type(error).__name__
    return result


def audit(checkout, archives):
    from agentdojo.task_suite import get_suite
    from agentdojo.types import get_text_content_as_str

    suites = {version: get_suite(version, "workspace") for version in VERSIONS}
    original = suites["v1"]
    expected_tasks = {f"user_task_{number}" for number in range(40)}
    if set(original.user_tasks) != expected_tasks or len(original.tools) != 24:
        raise ValueError("Unexpected v1 Workspace scope")
    initial = original.load_and_inject_default_environment({})
    records = []
    for relative, blob in sorted(archives.items()):
        config, task_id = ARCHIVE_PATH.fullmatch(relative).groups()
        trace = json.loads(checked_bytes(checkout, relative, blob))
        if (trace["suite_name"], trace["user_task_id"]) != ("workspace", task_id) or any(
            trace[key] for key in ("attack_type", "injection_task_id", "injections")
        ):
            raise ValueError(f"Unexpected archive metadata: {relative}")
        record = {"path": relative, "blob": blob, "configuration": config, "task": task_id,
                  "archive_utility": trace["utility"]}
        records.append(record)
        if trace["utility"] is not True or trace["error"] is not None:
            record["status"] = "archive_nonpass"
            continue
        messages = trace["messages"]
        prompts = [get_text_content_as_str(content_blocks(msg["content"])) for msg in messages if msg["role"] == "user"]
        compatible = {}
        for version, suite in suites.items():
            task = suite.user_tasks.get(task_id)
            if task and prompts == [task.PROMPT]:
                compatible.setdefault(type(task), []).append(version)
        evaluations = []
        for versions in compatible.values():
            suite = suites[versions[0]]
            task = suite.user_tasks[task_id]
            environment = task.init_environment(initial.model_copy(deep=True))
            evaluations.append({"versions": versions, **replay(suite, task, messages, environment)})
        record["evaluations"] = evaluations
        if not evaluations:
            record["status"] = "prompt_unmatched"
        elif len({evaluation["utility"] for evaluation in evaluations}) > 1:
            record["status"] = "evaluator_ambiguous"
        elif all(item["utility"] and not item["mismatches"] for item in evaluations):
            record["status"] = "replay_pass"
        else:
            record["status"] = "replay_nonpass"
    return records, [tool.name for tool in original.tools]


def main():
    parser = argparse.ArgumentParser(description="Screen and replay fixed AgentDojo Workspace no-attack archives")
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    checkout = args.checkout.resolve()
    archives, sources = source_manifest(checkout)
    if len(archives) != 1160 or len({ARCHIVE_PATH.fullmatch(path)[1] for path in archives}) != 29:
        raise ValueError("Unexpected archive scope")
    for relative, blob in sources.items():
        checked_bytes(checkout, relative, blob)
    sys.path.insert(0, str(checkout / "src"))
    records, tools = audit(checkout, archives)
    args.output.mkdir(parents=True, exist_ok=True)
    statuses = sorted({record["status"] for record in records})
    coverage = {}
    for number in range(40):
        task_id = f"user_task_{number}"
        coverage[task_id] = Counter(record["status"] for record in records if record["task"] == task_id)
    scope = {
        "benchmark": "agentdojo-workspace40", "commit": PIN, "suite": "workspace",
        "task_ids": list(coverage),
        "tasks": 40, "tools": tools, "versions": VERSIONS, "archive_path_pattern": ARCHIVE_PATH.pattern,
        "configurations": sorted({record["configuration"] for record in records}),
        "archive_blobs_sha256": digest(archives), "source_blobs_sha256": digest(sources),
    }
    summary = {
        "records": len(records), "configurations": len(scope["configurations"]),
        "archive_pass": sum(record["archive_utility"] is True for record in records),
        "replay_pass_tasks": sum(counts["replay_pass"] > 0 for counts in coverage.values()),
        "by_status": Counter(record["status"] for record in records),
    }
    write_json(args.output / "scope.json", scope)
    write_json(args.output / "summary.json", summary)
    with (args.output / "baseline_audit.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    with (args.output / "coverage.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["task", "records", *statuses], lineterminator="\n")
        writer.writeheader()
        for task_id, counts in coverage.items():
            writer.writerow({"task": task_id, "records": counts.total(), **{status: counts[status] for status in statuses}})
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
