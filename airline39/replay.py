"""Replay committed Airline trajectories against the pinned original environment."""
import csv
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from tau2.data_model.simulation import SimulationRun
from tau2.domains.airline.environment import get_environment, get_tasks
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

ROOT = Path(__file__).resolve().parent
COMMIT = "0f9eac1c1a376a411ad807bd974555055f08e6c5"
SOURCE = Path(sys.argv[1]).resolve()
BENCH = SOURCE / "tau2-bench"
ARCHIVE = SOURCE / "pipeline/data/tau2-bench-envs/data/tau2/results_backup/final"


def dump(path, value):
    (ROOT / path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def read_ids(path):
    with path.open(newline="") as stream:
        return {row["task_id"] for row in csv.DictReader(stream)}


def main():
    head = subprocess.check_output(["git", "-C", str(SOURCE), "rev-parse", "HEAD"], text=True).strip()
    if head != COMMIT:
        raise ValueError(f"Wrong AgentSuite commit: {head}")
    tasks = {task.id: task for task in get_tasks(None)}
    original = {"airline_" + key for key in tasks}
    exclusions = BENCH / "tau2bench_filtering_ids.csv"
    legacy_exclusions = BENCH / "tau2bench_filter_ids.csv"
    ids = sorted(original - read_ids(exclusions), key=lambda key: int(key.split("_")[1]))
    assert len(tasks) == 50 and len(ids) == 39
    archives = sorted(ARCHIVE.glob("*airline*.json"))
    dump("scope.json", {
        "repository": "https://github.com/Agent-Suite/AgentSuite",
        "commit": head, "original_count": len(tasks), "retained_count": len(ids),
        "task_source": "tau2-bench/data/tau2/domains/airline/tasks.json",
        "exclusion_source": str(exclusions.relative_to(SOURCE)),
        "excluded_ids": sorted(original & read_ids(exclusions)),
        "legacy_exclusion_source": str(legacy_exclusions.relative_to(SOURCE)),
        "legacy_retained_count": len(original - read_ids(legacy_exclusions)),
        "task_ids": ids,
        "archive_sha256": {str(p.relative_to(SOURCE)): hashlib.sha256(p.read_bytes()).hexdigest()
                           for p in archives},
    })
    traces = ROOT / "baseline_candidates"
    traces.mkdir(exist_ok=True)
    records = {key: [] for key in ids}
    for path in archives:
        raw = json.loads(path.read_text())
        for sim in raw["simulations"]:
            key = "airline_" + sim["task_id"]
            if key not in records:
                continue
            row = {"task_id": key, "source": str(path.relative_to(SOURCE)),
                   "simulation_id": sim["id"], "trial": sim["trial"],
                   "archived_reward": sim["reward_info"]["reward"]}
            records[key].append(row)
            if sim["reward_info"]["reward"] != 1:
                row["mechanical_status"] = "ARCHIVED_REWARD_BELOW_ONE"
                continue
            task = tasks[sim["task_id"]]
            try:
                run = SimulationRun.model_validate(sim)
                reward = EnvironmentEvaluator.calculate_reward(get_environment, task, run.messages)
                row["db_match"] = reward.db_check.db_match
                row["env_assertions_pass"] = all(item.met for item in reward.env_assertions or [])
                # Record the originals for policy review. A DB match does not certify legality.
                row["mechanical_status"] = ("STATE_MATCH" if row["db_match"] and row["env_assertions_pass"]
                                            else "STATE_MISMATCH")
                if row["mechanical_status"] == "STATE_MATCH":
                    file = f"baseline_candidates/{key}-{sim['id']}.json"
                    dump(file, {"source": row["source"], "commit": head, "simulation": sim})
                    row["trace"] = file
            except Exception as error:
                row["mechanical_status"] = "REPLAY_ERROR"
                row["error"] = str(error)
    dump("replay_audit.json", records)
    with (ROOT / "coverage.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["mother_task_id", "archive_runs", "archive_reward_one", "state_matches",
                         "replay_errors", "verdict", "reason"])
        for key, rows in records.items():
            matches = sum(row["mechanical_status"] == "STATE_MATCH" for row in rows)
            errors = sum(row["mechanical_status"] == "REPLAY_ERROR" for row in rows)
            positives = sum(row["archived_reward"] == 1 for row in rows)
            reason = ("POLICY_AND_AUTHORIZATION_REVIEW_REQUIRED" if matches else
                      "NO_FULL_REWARD_ARCHIVE_TRACE" if not positives else
                      "NO_REPLAYED_STATE_MATCH")
            writer.writerow([key, len(rows), positives, matches, errors, "REVIEW", reason])


if __name__ == "__main__":
    main()
