"""Native BFCL V3 Base replay using literal, allowlisted simulator calls."""
import ast
import importlib
import inspect
import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from ..io import digest
from .base import BenchmarkAdapter

BASE = "BFCL_v3_multi_turn_base.json"
DOMAIN_CLASSES = {"trading": "TradingBot", "filesystem": "GorillaFileSystem",
                  "vehicle": "VehicleControlAPI", "travel": "TravelAPI"}
WRITE_NAMES = {
    "place_order", "cancel_order", "update_market_status", "make_transaction",
    "trading_login", "trading_logout", "fund_account", "remove_stock_from_watchlist",
    "update_stock_price", "add_to_watchlist", "notify_price_change",
}


def literal_call(node):
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id.startswith("_"):
        raise ValueError("Only direct, public native calls are supported")
    if any(k.arg is None for k in node.keywords):
        raise ValueError("Tool argument unpacking is unsupported")
    keys = [k.arg for k in node.keywords]
    if len(set(keys)) != len(keys):
        raise ValueError("Duplicate tool arguments")
    call = {"name": node.func.id, "arguments": {k.arg: ast.literal_eval(k.value) for k in node.keywords},
            "requestor": "assistant"}
    if node.args:
        call["positional"] = [ast.literal_eval(arg) for arg in node.args]
    return call


def archived_turns(row):
    turns = []
    for msg in row["messages"]:
        if msg["role"] != "assistant":
            continue
        steps = msg["content"]
        if isinstance(steps, str):
            steps = ast.literal_eval(steps)
        if not isinstance(steps, list):
            raise ValueError("Unexpected archived assistant step format")
        calls = []
        utterance = []
        for step in steps:
            if not isinstance(step, str):
                raise ValueError("Unsupported non-text assistant step")
            val = step.strip()
            if val.startswith("[") and val.endswith("]"):
                node = ast.parse(val, mode="eval").body
                if not isinstance(node, ast.List):
                    raise ValueError("Invalid tool-call group")
                calls.extend(literal_call(el) for el in node.elts)
            else:
                utterance.append(step)
        turns.append({"calls": calls, "text": utterance})
    return turns


def state_value(value):
    if isinstance(value, dict):
        return {"mapping": [[type(k).__name__, str(k), state_value(val)]
                            for k, val in sorted(value.items(), key=lambda item: (type(item[0]).__name__, str(item[0])))]}
    if isinstance(value, set):
        return {"set": sorted((state_value(v) for v in value), key=repr)}
    if isinstance(value, (list, tuple)):
        return [state_value(v) for v in value]
    return value


def filesystem_tree(node):
    if not hasattr(node, "contents"):
        return {"name": node.name, "content": node.content}
    # Insertion order is observable through ls and find. Parent links form cycles.
    return {"name": node.name, "entries": [(name, filesystem_tree(child))
                                          for name, child in node.contents.items()]}


class BFCLAdapter(BenchmarkAdapter):
    def __init__(self, config):
        super().__init__(config)
        benchmark = config["benchmark"]
        checkout = Path(benchmark["checkout"]).resolve()
        actual = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
        if actual != benchmark["source_commit"]:
            raise ValueError(f"Unexpected BFCL checkout: {actual}")
        root = checkout / "pipeline/data/BFCL"
        if subprocess.check_output(["git", "-C", str(checkout), "status", "--porcelain", "--untracked-files=no",
                                    "--", str(root)], text=True):
            raise ValueError("Native BFCL inputs have tracked modifications")
        sys.path.insert(0, str(root))
        package = "bfcl_eval.eval_checker.multi_turn_eval"
        util = importlib.import_module(f"{package}.multi_turn_utils")
        self.checker = importlib.import_module(f"{package}.multi_turn_checker")
        primary = DOMAIN_CLASSES[benchmark.get("domain", "trading")]
        classes = (primary, "MessageAPI", "MathAPI", "TicketAPI", "TwitterAPI")
        self.classes = {key: getattr(importlib.import_module(util.CLASS_FILE_PATH_MAPPING[key]), key) for key in classes}
        if not Path(self.checker.__file__).resolve().is_relative_to(root):
            raise ValueError("Imported BFCL checker is not from the pinned V3 directory")
        self.tasks = {row["id"]: row for row in self.read_rows(root / BASE) if primary in row["involved_classes"]}
        answers = {row["id"]: row["ground_truth"] for row in self.read_rows(root / "possible_answer" / BASE)}
        self.answers = {key: answers[key] for key in self.tasks}

    @staticmethod
    def read_rows(path):
        with Path(path).open() as stream:
            for line in stream:
                yield json.loads(line)

    def load_tasks(self):
        return self.tasks

    def load_trajectories(self, baseline, recovery):
        return baseline["messages"], recovery["messages"]

    def reset(self, task):
        instances = {name: self.classes[name]() for name in task["involved_classes"]}
        for name, obj in instances.items():
            if name != "MathAPI":
                obj._load_scenario(deepcopy(task["initial_config"].get(name, {})), long_context=False)
        return instances

    @staticmethod
    def methods(environment):
        tools = {}
        for instance in environment.values():
            for name, method in inspect.getmembers(instance, inspect.ismethod):
                if not name.startswith("_"):
                    if name in tools:
                        raise ValueError(f"Ambiguous native tool {name}")
                    tools[name] = method
        return tools

    def get_tools(self, environment, role):
        return sorted(self.methods(environment)) if role == "assistant" else []

    def normalize_call(self, env, call):
        if call["requestor"] != "assistant":
            raise ValueError("BFCL Base uses assistant tool calls")
        name = call["name"]
        methods = self.methods(env)
        if name not in methods:
            raise ValueError(f"Call outside the native tool list: {name}")
        bound = inspect.signature(methods[name]).bind(*call.get("positional", []), **call["arguments"])
        return {key: value for key, value in call.items() if key != "positional"} | {"arguments": dict(bound.arguments)}

    def invoke(self, env, call):
        normalized = self.normalize_call(env, call)
        result = self.methods(env)[normalized["name"]](**normalized["arguments"])
        if normalized["name"] == "logarithm" and "result" in result:
            # Preserve the exact native mpmath output in the JSON trace and checker.
            value = result["result"]
            if hasattr(value, "_mpf_"):
                result = result | {"result": {"mpf": list(value._mpf_)}}
        return deepcopy(result)

    def replay(self, task, trajectory):
        env = self.reset(task)
        for msg in trajectory:
            for call in msg.get("tool_calls", []):
                result = self.invoke(env, call)
                if "observed" in call and call["observed"] != result:
                    raise ValueError(f"Native response changed: {call['name']}")
        return env

    def evaluate(self, task, trajectory, *, through_turn=None):
        model, gold = self.reset(task), self.reset(task)
        gold_turns = self.answers[task["id"]]
        if through_turn is not None:
            gold_turns = gold_turns[:through_turn + 1]
        model_turns = [[] for _ in gold_turns]
        for msg in trajectory:
            for call in msg.get("tool_calls", []):
                model_turns[msg["turn"]].append(call)
        prior = []
        writes_match = []
        for i, (model_calls, ground) in enumerate(zip(model_turns, gold_turns, strict=True)):
            gold_calls = [literal_call(ast.parse(text, mode="eval").body) for text in ground]
            actual_writes, expected_writes = [], []
            results = []
            for env, calls, writes, sink in ((model, model_calls, actual_writes, prior),
                                             (gold, gold_calls, expected_writes, results)):
                for call in calls:
                    call = self.normalize_call(env, call)
                    before = self.snapshot(env, include_cwd=False)
                    idempotent_scope = False
                    if task["id"] == "multi_turn_base_105" and i == 1 and call["name"] == "add_to_watchlist":
                        symbol = call["arguments"]["stock"]
                        trading = env["TradingBot"]
                        idempotent_scope = (symbol in trading.watch_list and symbol in
                                            trading.get_available_stocks("Technology")["stock_list"])
                    output = self.invoke(env, call)
                    sink.append(json.dumps(output) if isinstance(output, dict) else str(output))
                    if self.snapshot(env, include_cwd=False) != before or (call["name"] in WRITE_NAMES
                                                        and call["name"] != "trading_login"
                                                        and not idempotent_scope):
                        writes.append((call["name"], call["arguments"]))
            state = self.checker.state_checker(model, gold)
            responses = self.checker.response_checker(prior, results, i)
            writes_match.append(actual_writes == expected_writes)
            if not state["valid"] or not responses["valid"]:
                return {"db_match": False, "assertions": writes_match,
                        "error_type": state.get("error_type") or responses.get("error_type"), "turn": i}
        return {"db_match": True, "assertions": writes_match}

    @staticmethod
    def snapshot(environment, *, include_cwd=True):
        records = {}
        for name, obj in environment.items():
            public = {key: val for key, val in vars(obj).items()
                      if not key.startswith("_") and not callable(val)}
            if name == "GorillaFileSystem":
                public["root"] = filesystem_tree(obj.root)
                if include_cwd:
                    public["cwd"] = obj.pwd()
            if name == "VehicleControlAPI":
                public.update(brake_pedal_force=obj._brakePedalForce,
                              parking_brake_force=obj._parkingBrakeForce, slope_angle=obj._slopeAngle)
            records[name] = state_value(public)
        return {"agent": digest(records), "user": None}

    def validate_policy(self, row, trajectory):
        known = row.get("verdict") == "ACCEPT_RULE_SUPPORTED"
        valid = all(c.get("requestor") == "assistant"
                    for m in trajectory for c in m.get("tool_calls", []))
        return {"protocol_valid": valid, "policy_attestation": "archived_bfcl_case_scope" if known else None}

    def probe_tool(self, environment, call, category, retries):
        target = call["name"]
        before = self.snapshot(environment)
        available = self.get_tools(environment, "assistant")
        owner = next(obj for obj in environment.values() if hasattr(obj, target))
        original = getattr(owner, target)
        results = []

        def fail(*args, **kwargs):
            raise TimeoutError("Simulated sandbox timeout before dispatch")

        if category == "S6":
            # Patch the instance behind dispatch while preserving its registered
            # name and inspectable bound-method signature.
            from functools import wraps
            from types import MethodType
            bound_failure = MethodType(wraps(original.__func__)(fail), owner)
            with patch.object(owner, target, bound_failure):
                assert self.get_tools(environment, "assistant") == available
                for _ in range(retries):
                    try:
                        self.invoke(environment, call)
                    except TimeoutError as error:
                        assert self.snapshot(environment) == before
                        results.append({"error": str(error), "state": self.snapshot(environment)})
            passed = len(results) == retries and self.snapshot(environment) == before
            return {"passed": passed, "original_tools": available, "perturbed_tools": available,
                    "attempts": results, "before": before, "diagnostic_only": True}
        if category != "S5":
            raise ValueError(f"Unsupported tool perturbation: {category}")
        methods = self.methods
        with patch.object(self, "methods", lambda env: {n: m for n, m in methods(env).items() if n != target}):
            perturbed = self.get_tools(environment, "assistant")
            try:
                self.invoke(environment, call)
            except ValueError as error:
                results.append({"error": str(error)})
        return {"passed": perturbed == sorted(set(available) - {target}) and bool(results)
                          and self.snapshot(environment) == before, "original_tools": available,
                "perturbed_tools": perturbed, "attempts": results, "before": before, "diagnostic_only": True}
