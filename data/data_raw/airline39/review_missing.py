"""Replay all publicly archived attempts for the three tasks without archived reward 1."""
import csv
import json
from collections import Counter

from tau2.data_model.simulation import SimulationRun
from tau2.domains.airline.environment import get_environment, get_tasks
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

from replay import ARCHIVE, ROOT, SOURCE, dump

ids = {"23", "32", "39"}
records = {key: [] for key in ids}
for path in sorted(ARCHIVE.glob("*airline*.json")):
    for sim in json.loads(path.read_text())["simulations"]:
        key = sim["task_id"]
        if key not in ids:
            continue
        row = {"source": str(path.relative_to(SOURCE)), "simulation_id": sim["id"],
               "trial": sim["trial"], "archived_reward": sim["reward_info"]["reward"],
               "archived_reward_breakdown": sim["reward_info"]["reward_breakdown"]}
        records[key].append(row)
        try:
            run = SimulationRun.model_validate(sim)
            task = next(task for task in get_tasks(None) if task.id == key)
            details = EnvironmentEvaluator.calculate_reward(get_environment, task, run.messages)
            row["result"] = "STATE_MATCH" if details.db_check.db_match else "STATE_MISMATCH"
        except (ValueError, AssertionError) as error:
            row["result"] = "REPLAY_ERROR"
            row["error"] = str(error)
dump("missing_baseline_replays.json", records)
with (ROOT / "coverage.csv").open(newline="") as stream:
    rows = list(csv.reader(stream))
for row in rows[1:]:
    key = row[0].removeprefix("airline_")
    if key in ids and row[5] == "REVIEW":
        counts = Counter(run["result"] for run in records[key])
        row[6] = "Additional archival replays: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
with (ROOT / "coverage.csv").open("w", newline="") as stream:
    csv.writer(stream).writerows(rows)
