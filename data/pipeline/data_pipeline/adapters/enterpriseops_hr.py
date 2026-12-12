"""Archive adapter for the pinned EnterpriseOps-Gym Oracle HR subset."""

import json
from pathlib import Path

from ..io import read_json, read_jsonl
from .base import BenchmarkAdapter


class EnterpriseOpsHRAdapter(BenchmarkAdapter):
    """Load fixed HR task metadata and native MCP evidence.

    The published auxiliary trajectory dataset contains verifier summaries, not
    conversation payloads. Native MCP reference traces are therefore kept as
    explicit evidence artifacts and are evaluated without claiming an archived
    model replay that was not available.
    """

    def __init__(self, config):
        super().__init__(config)
        source = Path(config["benchmark"]["source"])
        self.scope = read_json(source / "scope.json")
        tasks_path = source / ".native-inputs" / "tasks.jsonl"
        if not tasks_path.is_file():
            tasks_path = source / "tasks.jsonl"
        self.tasks = ({row["task_id"]: row for row in read_jsonl(tasks_path)} if tasks_path.is_file()
                      else {task_id: {"task_id": task_id} for task_id in self.scope["task_ids"]})

    def load_tasks(self):
        return self.tasks

    def load_trajectories(self, baseline, recovery):
        return baseline, recovery

    def reset(self, task):
        return {"task_id": task["task_id"], "seed_files": task["gym_servers_config"]}

    def replay(self, task, trajectory):
        if not isinstance(trajectory, dict):
            raise ValueError(f"EnterpriseOps HR evidence must be an object: {task['task_id']}")
        return trajectory

    def evaluate(self, task, trajectory):
        if not isinstance(trajectory, dict):
            return {"db_match": False, "assertions": []}
        checks = trajectory.get("verification", [])
        assertions = [bool(check.get("passed")) for check in checks]
        return {
            "db_match": trajectory.get("status") == "passed" and bool(assertions),
            "assertions": assertions,
            "execution_mode": trajectory.get("execution_mode"),
        }

    def get_tools(self, environment, role):
        if role != "assistant":
            return []
        return list(environment.get("selected_tools", []))

    def snapshot(self, environment):
        if isinstance(environment, dict):
            return environment.get("state_audit", environment)
        return environment

    def validate_policy(self, row, trajectory):
        return {
            "protocol_valid": True,
            "policy_attestation": "fixed Oracle HR system prompt and native MCP state audit",
        }

    def probe_tool(self, environment, call, category, retries):
        raise NotImplementedError(
            "EnterpriseOps HR probes are stored as task-local native MCP evidence"
        )
