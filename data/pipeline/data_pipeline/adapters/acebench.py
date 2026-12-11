"""Replay ACEBench English Agent archives through pinned native objects."""
import ast
import csv
import importlib
import inspect
import json
import sys
from copy import deepcopy
from pathlib import Path

from ..io import checked_path, file_hash, read_json, read_jsonl
from .base import BenchmarkAdapter
from .bfcl import literal_call

SAVED_FIELDS = {
    "BaseApi": ("wifi", "logged_in"), "MessageApi": ("inbox",),
    "ReminderApi": ("reminder_list",), "FoodPlatform": ("users", "logged_in_users", "orders"),
    "Travel": ("users", "reservations"),
}


STEP_NOTICE = "Please do not ask me any questions, use the known conditions to solve the problem"


def archived_batches(messages, allow_step_notice=False):
    pending = None
    for index, message in enumerate(messages):
        role, content = message["role"], message["content"]
        if role == "tool":
            if pending is None and allow_step_notice and content == STEP_NOTICE:
                continue
            if pending is None or not isinstance(content, str):
                raise ValueError("Unpaired or non-text archived tool response")
            yield pending | {"response_index": index, "archived_response": content}
            pending = None
            continue
        if pending is not None or role not in {"assistant", "user"} or not isinstance(content, str):
            raise ValueError("Invalid archived message sequence")
        if role == "assistant" and content.lstrip().startswith("["):
            node = ast.parse(content.strip(), mode="eval").body
            if not isinstance(node, ast.List) or not node.elts:
                raise ValueError("Expected a nonempty list of literal calls")
            try:
                calls = [literal_call(call) for call in node.elts]
            except ValueError as error:
                raise ValueError(f"Invalid literal tool call at message {index}") from error
            pending = {"message_index": index, "calls": calls}
    if pending is not None:
        raise ValueError("Tool batch lacks a response")


def archive_text(result):
    if isinstance(result, dict):
        return " ".join(f"{key}: {value}" for key, value in result.items())
    return str(result)


class ACEBenchAdapter(BenchmarkAdapter):
    def __init__(self, config):
        super().__init__(config)
        benchmark = config["benchmark"]
        self.root = (Path(benchmark["checkout"]) / "ACEBench").resolve()
        inventory = read_json(Path(benchmark["source"]) / "source_index.json")
        if (inventory["commit"] != benchmark["source_commit"]
                or inventory["dataset_revision"] != benchmark["trajectory_revision"]):
            raise ValueError("ACEBench source or archive revision mismatch")
        for reference, expected in inventory["source_hashes"].items():
            if file_hash(checked_path(self.root, reference)) != expected:
                raise ValueError(f"Changed pinned ACEBench source: {reference}")
        self.inventory = inventory
        sys.path.insert(0, str(self.root))
        self.tasks, self.answers, self.scope_groups, self.classes = {}, {}, {}, {}
        with (self.root / "acebench_filtering_ids.csv").open(encoding="utf-8", newline="") as source:
            exclusions = {row["task_id"] for row in csv.DictReader(source)}
        self.checker = self.native_module("model_eval.checker").agent_checker
        for subset in ("turn", "step"):
            namespace = f"model_inference.multi_{subset}"
            native = self.native_module(f"{namespace}.multi_{subset}_utils")
            self.classes[subset] = {name: getattr(self.native_module(native.CLASS_FILE_PATH_MAPPING_EN[name]), name)
                                    for name in SAVED_FIELDS}
            name = f"data_agent_multi_{subset}.json"
            fixed = self.root / "data_all_fixed/data_en"
            original = self.root / "data_all/data_en"
            tasks = {row["id"]: row for row in read_jsonl(fixed / name)}
            gold = {row["id"]: row for row in read_jsonl(fixed / "possible_answer" / name)}
            old = {row["id"]: row for row in read_jsonl(original / name)}
            old_gold = {row["id"]: row for row in read_jsonl(original / "possible_answer" / name)}
            if not tasks.keys() == gold.keys() == old.keys() == old_gold.keys():
                raise ValueError(f"Inconsistent ACEBench {subset} task IDs")
            kept = sorted(tasks.keys() - exclusions, key=lambda key: int(key.rsplit("_", 1)[1]))
            self.scope_groups[subset] = {"original": len(tasks), "retained": kept,
                                         "excluded": sorted(tasks.keys() & exclusions)}
            for key in kept:
                self.tasks[key] = tasks[key] | {"subset": subset, "original_question": old[key]["question"],
                    "task_changed_fields": sorted(field for field in tasks[key] if tasks[key][field] != old[key][field]),
                    "gold_changed_fields": sorted(field for field in gold[key] if gold[key][field] != old_gold[key][field])}
                self.answers[key] = gold[key]

    def native_module(self, name):
        module = importlib.import_module(name)
        path = Path(module.__file__).resolve()
        if not path.is_relative_to(self.root) or path.relative_to(self.root).as_posix() not in self.inventory["source_hashes"]:
            raise ValueError(f"Unpinned ACEBench module: {name}")
        return module

    def load_tasks(self):
        return self.tasks

    def load_trajectories(self, baseline, recovery):
        return baseline["messages"], recovery["messages"]

    def reset(self, task):
        instances = {}
        for name in task["involved_classes"]:
            instance = self.classes[task["subset"]][name]()
            for section in (name, "BaseApi"):
                instance._load_scenario(deepcopy(task["initial_config"].get(section, {})), long_context=False)
            instances[name] = instance
        return {"instances": instances, "registered": {tool["name"] for tool in task["function"]}}

    def methods(self, environment, name):
        if name.startswith("_") or name not in environment["registered"]:
            raise ValueError(f"Unregistered tool: {name}")
        methods = [method for instance in environment["instances"].values()
                   if inspect.ismethod(method := getattr(instance, name, None))]
        if not methods:
            raise ValueError(f"No native method: {name}")
        return methods

    def get_tools(self, environment, role):
        if role != "assistant":
            return []
        return sorted(name for name in environment["registered"] if any(
            inspect.ismethod(getattr(instance, name, None)) for instance in environment["instances"].values()))

    def invoke(self, environment, call):
        methods = self.methods(environment, call["name"])
        arguments = call["arguments"]
        positional = call.get("positional", [])
        for method in methods:
            inspect.signature(method).bind(*positional, **arguments)
        for method in methods:
            result = method(*deepcopy(positional), **deepcopy(arguments))
        return deepcopy(result)

    def snapshot(self, environment):
        return json.loads(json.dumps({name: vars(instance) for name, instance in environment["instances"].items()}))

    def score(self, task, environment):
        state = self.snapshot(environment)
        projected = {name: {field: state[name][field] for field in SAVED_FIELDS[name]} for name in state}
        gold = {name: fields for item in self.answers[task["id"]]["ground_truth"] for name, fields in item.items()}
        checks = {name: self.checker({name: projected[name]}, {name: fields})
                  for name, fields in gold.items() if name in projected}
        return {"db_match": projected.keys() == gold.keys() and all(check["valid"] for check in checks.values()),
                "exact_gold_match": projected == gold, "checks": checks, "scored_state": projected,
                "missing_gold_classes": sorted(gold.keys() - projected.keys()),
                "unexpected_native_classes": sorted(projected.keys() - gold.keys())}

    def replay_native(self, task, messages, *, verify_responses=True):
        environment = self.reset(task)
        transcript = []
        for batch in archived_batches(messages, allow_step_notice=task["subset"] == "step"):
            responses = [self.invoke(environment, call) for call in batch["calls"]]
            observed = " ".join(map(archive_text, responses))
            if verify_responses and observed != batch["archived_response"]:
                raise ValueError(f"Native response changed at message {batch['response_index']}")
            transcript.append(batch | {"responses": responses, "response_matches": observed == batch["archived_response"]})
        if not transcript:
            raise ValueError("No archived tool calls")
        return environment, transcript

    def replay(self, task, trajectory):
        return self.replay_native(task, trajectory)[0]

    def evaluate(self, task, trajectory):
        return self.score(task, self.replay(task, trajectory)) | {"assertions": []}

    def validate_policy(self, row, trajectory):
        raise NotImplementedError("ACEBench authorization is assessed by the scenario verifier")

    def probe_tool(self, environment, call, category, retries):
        raise NotImplementedError("ACEBench probes are implemented by the scenario verifier")
