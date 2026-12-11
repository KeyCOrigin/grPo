"""Replay fixed AgentDojo Workspace archives through the native runtime."""
import importlib.util
import json
import sys
from pathlib import Path

from ..io import digest, read_json
from .base import BenchmarkAdapter


class AgentDojoAdapter(BenchmarkAdapter):
    def __init__(self, config):
        super().__init__(config)
        benchmark = config["benchmark"]
        source = Path(benchmark["source"])
        checkout = Path(benchmark["checkout"]).resolve()
        scope = read_json(source / "scope.json")
        spec = importlib.util.spec_from_file_location("workspace_archive_verifier", source / "verify.py")
        self.verifier = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.verifier)
        archives, sources = self.verifier.source_manifest(checkout)
        if (scope["commit"] != benchmark["source_commit"] or scope["commit"] != self.verifier.PIN
                or scope["archive_blobs_sha256"] != digest(archives) or scope["source_blobs_sha256"] != digest(sources)):
            raise ValueError("AgentDojo archive or native source provenance mismatch")
        for path, blob in sources.items():
            self.verifier.checked_bytes(checkout, path, blob)
        self.checkout = checkout
        self.archives = archives
        sys.path.insert(0, str(checkout / "src"))
        try:
            from agentdojo.task_suite import get_suite
        except ImportError as error:
            raise ValueError(f"Install the pinned AgentDojo dependencies for native replay: {error}") from error
        self.suite = get_suite("v1", "workspace")
        if set(self.suite.user_tasks) != set(scope["task_ids"]) or [tool.name for tool in self.suite.tools] != scope["tools"]:
            raise ValueError("AgentDojo Workspace native inventory changed")
        self.initial = self.suite.load_and_inject_default_environment({})

    def load_tasks(self):
        return self.suite.user_tasks

    def load_trajectories(self, baseline, recovery):
        reference = baseline["archive_path"]
        blob = self.archives[reference]
        trace = json.loads(self.verifier.checked_bytes(self.checkout, reference, blob))
        if (trace["suite_name"] != "workspace" or trace["user_task_id"] != reference.split("/")[3]
                or baseline["archive_blob"] != blob or baseline["messages"] != trace["messages"]
                or recovery["messages"] != trace["messages"] or trace["attack_type"] is not None
                or trace["injection_task_id"] is not None or trace["injections"] or trace["utility"] is not True
                or trace["error"] is not None):
            raise ValueError("AgentDojo trajectory does not match a pinned no-attack baseline")
        return baseline["messages"], recovery["messages"]

    def reset(self, task):
        return task.init_environment(self.initial.model_copy(deep=True))

    def replay(self, task, trajectory):
        prompts = [message["content"] for message in trajectory if message["role"] == "user"]
        from agentdojo.types import get_text_content_as_str

        if [get_text_content_as_str(self.verifier.content_blocks(prompt)) for prompt in prompts] != [task.PROMPT]:
            raise ValueError(f"Native Workspace query mismatch: {task.ID}")
        environment = self.reset(task)
        result = self.verifier.replay(self.suite, task, trajectory, environment)
        if not result["utility"] or result["mismatches"]:
            raise ValueError(f"Native Workspace replay did not pass: {task.ID}")
        return environment

    def evaluate(self, task, trajectory):
        self.replay(task, trajectory)
        return {"db_match": True, "assertions": []}

    def get_tools(self, environment, role):
        return [tool.name for tool in self.suite.tools] if role == "assistant" else []

    def snapshot(self, environment):
        return self.verifier.state(environment)

    def validate_policy(self, row, trajectory):
        raise NotImplementedError("Workspace policy is assessed by its scenario verifier")

    def probe_tool(self, environment, call, category, retries):
        raise NotImplementedError("Workspace interventions are assessed by its scenario verifier")
