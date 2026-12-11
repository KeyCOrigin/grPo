"""Replay the pinned native τ² simulator without changing its policy."""
import importlib
import subprocess
from pathlib import Path
from unittest.mock import patch

from .base import BenchmarkAdapter


class Tau2Adapter(BenchmarkAdapter):
    def __init__(self, config):
        super().__init__(config)
        benchmark = config["benchmark"]
        self.domain = benchmark["domain"]
        checkout = Path(benchmark["checkout"]).resolve()
        expected = benchmark["source_commit"]
        actual = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
        if expected != actual:
            raise ValueError(f"Expected AgentSuite {expected}, found {actual}")
        if subprocess.check_output(["git", "-C", str(checkout), "status", "--porcelain", "--untracked-files=no"],
                                   text=True):
            raise ValueError("The pinned AgentSuite checkout has tracked modifications")
        module = importlib.import_module(f"tau2.domains.{self.domain}.environment")
        if not Path(module.__file__).resolve().is_relative_to(checkout):
            raise ValueError("Imported tau2 is not from the pinned AgentSuite checkout")
        from pydantic import TypeAdapter
        from tau2.data_model.message import Message, ToolCall
        from tau2.evaluator.evaluator_env import EnvironmentEvaluator

        from tau2.utils.utils import DATA_DIR
        if Path(DATA_DIR).resolve() != checkout / "tau2-bench" / "data":
            raise ValueError("tau2 data directory is not from the pinned checkout")

        self.factory = module.get_environment
        self.tasks = {task.id: task for task in module.get_tasks(None)}
        self.messages = TypeAdapter(list[Message])
        self.call_type = ToolCall
        self.evaluator = EnvironmentEvaluator

    def load_tasks(self):
        return self.tasks

    def load_trajectories(self, baseline, recovery):
        return [trace.get("messages") or trace["simulation"]["messages"] for trace in (baseline, recovery)]

    def reset(self, task):
        return self.replay(task, [])

    def replay(self, task, trajectory):
        env = self.factory()
        state = task.initial_state
        env.set_state(state.initialization_data if state else None,
                      state.initialization_actions if state else None,
                      self.messages.validate_python(trajectory))
        return env

    def evaluate(self, task, trajectory):
        result = self.evaluator.calculate_reward(self.factory, task, self.messages.validate_python(trajectory))
        return {"db_match": bool(result.db_check and result.db_check.db_match),
                "assertions": [check.met for check in result.env_assertions or []]}

    def get_tools(self, environment, role):
        toolkit = environment.user_tools if role == "user" else environment.tools
        return sorted(toolkit.get_tools()) if toolkit is not None else []

    def snapshot(self, environment):
        return {"agent": environment.get_db_hash(), "user": environment.get_user_db_hash()}

    def validate_policy(self, row, trajectory):
        # Domain authorization was adjudicated in the pinned source record. The
        # adapter checks native protocol here and reports the evidence origin.
        policy_supported = row.get("verdict") == "ACCEPT_RULE_SUPPORTED"
        valid = all(len(message.get("tool_calls") or []) <= 1 and
                    not (message.get("tool_calls") and message.get("content"))
                    for message in trajectory if message.get("role") == "assistant")
        return {"protocol_valid": valid, "policy_attestation": "archived" if policy_supported else None}

    def probe_tool(self, environment, original, category, retries):
        role = original["requestor"]
        toolkit = environment.user_tools if role == "user" else environment.tools
        target = original["name"]
        catalogue = self.get_tools(environment, role)
        if target not in catalogue:
            raise ValueError(f"Target absent before perturbation: {role}/{target}")
        dispatch = type(toolkit).use_tool
        registry = toolkit.tools

        def failed_call(obj, tool_name, **kwargs):
            if obj is toolkit and tool_name == target:
                raise RuntimeError("Pipeline probe: persistent pre-dispatch failure")
            return dispatch(obj, tool_name, **kwargs)

        def restricted_tools(obj):
            return {name: fn for name, fn in registry.items() if name != target} if obj is toolkit else original_tools.fget(obj)

        original_tools = type(toolkit).tools
        perturbation = (patch.object(type(toolkit), "tools", property(restricted_tools)) if category == "S5"
                        else patch.object(type(toolkit), "use_tool", failed_call))
        before = self.snapshot(environment)
        attempts = []
        with perturbation:
            perturbed = self.get_tools(environment, role)
            for attempt in range(1 if category == "S5" else retries):
                native = self.call_type.model_validate(original | {"id": f"pipeline-probe-{attempt}"})
                result = environment.get_response(native)
                attempts.append({"call": native.model_dump(mode="json"),
                                 "response": result.model_dump(mode="json", exclude={"timestamp"}),
                                 "state": self.snapshot(environment)})
        expected = sorted(set(catalogue) - {target}) if category == "S5" else catalogue
        signature = "not found" if category == "S5" else "persistent pre-dispatch failure"
        passed = perturbed == expected and all(a["response"]["error"] and signature in a["response"]["content"]
                                               and a["state"] == before for a in attempts)
        return {"passed": passed, "before": before, "original_tools": catalogue, "perturbed_tools": perturbed,
                "attempts": attempts, "role": role, "tool": target, "diagnostic_only": True}
