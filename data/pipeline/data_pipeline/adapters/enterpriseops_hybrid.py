"""Import benchmark-local Hybrid evidence; live replay uses per-service sessions."""

from pathlib import Path

from ..io import read_json, read_jsonl
from .base import BenchmarkAdapter


class EnterpriseOpsHybridAdapter(BenchmarkAdapter):
    def __init__(self, config):
        super().__init__(config)
        self.source = Path(config["benchmark"]["source"])

    def load_tasks(self):
        tasks = self.source / ".native-inputs" / "tasks.jsonl"
        if tasks.is_file():
            return {row["task_id"]: row for row in read_jsonl(tasks)}
        return {task_id: {"task_id": task_id} for task_id in read_json(self.source / "scope.json")["task_ids"]}

    def load_trajectories(self, baseline, recovery):
        return baseline, recovery

    def replay(self, task, trajectory):
        raise NotImplementedError("Use the Hybrid replay harness with all native services")

    def reset(self, task):
        return {"task_id": task["task_id"], "seed_files": task["gym_servers_config"], "selected_tools": task["selected_tools"]}

    def evaluate(self, task, trajectory):
        checks = [bool(check.get("passed")) for check in trajectory.get("verification", [])]
        return {"db_match": trajectory.get("status") == "passed" and bool(checks), "assertions": checks,
                "execution_mode": trajectory.get("execution_mode")}

    def get_tools(self, environment, role):
        return list(environment.get("selected_tools", [])) if role == "assistant" else []

    def snapshot(self, environment):
        return environment.get("state_audit", environment)

    def validate_policy(self, row, trajectory):
        return {"protocol_valid": False, "policy_attestation": "archive only"}

    def probe_tool(self, environment, call, category, retries):
        raise NotImplementedError("Hybrid probes require independent seeds for all task services")
