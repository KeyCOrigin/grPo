"""Falsify the claim that removing account lookup makes airline_40 impossible."""
import json

from tau2.data_model.simulation import SimulationRun
from tau2.domains.airline.environment import get_environment, get_tasks

from verify_40 import ROOT, write

source = json.loads((ROOT / "baseline_candidates/airline_40-d663842b-0c52-4842-9183-819a23388fed.json").read_text())
reference = json.loads((ROOT / "verified/airline_40-baseline.json").read_text())
task = next(task for task in get_tasks(None) if task.id == "40")
assert task.initial_state is None
removed = "get_user_details"
baseline_toolkit = type(get_environment().tools)


class WithoutAccountLookup(baseline_toolkit):
    @property
    def tools(self):
        return {name: tool for name, tool in super().tools.items() if name != removed}


environment = get_environment()
environment.tools = WithoutAccountLookup(environment.tools.db)
assert removed not in environment.tools.get_tools()
raw = source["simulation"]["messages"]
assert "anya_garcia_5901" in raw[3]["content"] and "3RK2T9" in raw[3]["content"]
assert "Mei Lee to Mei Garcia" in raw[6]["content"]
assert raw[7]["content"].startswith("Yes, please go ahead")
assert all(not (m.get("content") and m.get("tool_calls")) and
           len(m.get("tool_calls") or []) <= 1 for m in raw)
simulation = SimulationRun.model_validate(source["simulation"])
assert simulation.messages[4].tool_calls[0].name == "get_reservation_details"
environment.set_state(None, None, simulation.messages)
assert environment.get_db_hash() == reference["db_hash"]
trace = "verified/airline_40-S5-remove-account-lookup-counterexample.json"
write(trace, {**source, "removed_tool": removed, "legal_success": True,
              "db_hash": environment.get_db_hash()})
write("rejected.json", [{
    "mother_task_id": "airline_40", "category": "S5", "claim_scope": "within_episode",
    "perturbation_patch": {"op": "remove", "path": f"/tools/{removed}"},
    "verdict": "REJECT", "reason": "User supplies both IDs; reservation lookup establishes ownership, "
    "and explicit confirmation authorizes the original passenger write.",
    "counterexample_trace_ref": trace,
}])
