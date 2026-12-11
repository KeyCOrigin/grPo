"""Collect pinned Tool-Bench task inputs and completed stock Harbor evidence."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess


TASKS = {
    "github": ["approve-merge-dependency-bump", "triage-duplicate-charge", "file-login-bug",
               "ci-failure-root-cause"],
    "gitlab": ["approve-and-merge-hotfix", "answer-changelog-review-thread",
               "file-circuit-breaker-issue", "diagnose-failed-pipeline"],
    "multi": ["argocd-degraded-gitlab-commit", "vercel-deploy-github-pr-lookup"],
}
PIN = "285b5896e3487b0e052bda1b606e0ae1863bc4a8"


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def collect(checkout, campaign, output):
    actual = subprocess.check_output(["git", "-C", checkout, "rev-parse", "HEAD"], text=True).strip()
    if actual != PIN:
        raise ValueError(f"Expected pinned Tool-Bench {PIN}, found {actual}")
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    for group, tasks in TASKS.items():
        for name in tasks:
            task = f"code__{group}__{name}"
            source = checkout / "scenarios" / "code" / group / name
            files = {str(file.relative_to(source)): digest(file)
                     for file in sorted(source.rglob("*")) if file.is_file()}
            if "scenario.toml" not in files or "instruction.md" not in files:
                raise ValueError(f"Missing pinned inputs for {task}")
            official_task = checkout / "tasks" / task
            contract = {rel: digest(official_task / rel)
                        for rel in ("tests/expect.json", "tests/test.sh", "solution/solve.sh")}
            row = {"task_id": task, "scenario": str(source.relative_to(checkout)), "source_sha256": files,
                   "official_task_sha256": contract,
                   "original_query": (source / "instruction.md").read_text().strip(),
                   "scope": "cross_service_screen" if group == "multi" else "single_service",
                   "trials": {}}
            for agent, expected in [("oracle", 1), ("nop", 0)]:
                group_dir = group if group != "multi" else "multi-" + name.split("-", 1)[0]
                job = campaign / group_dir / "jobs" / f"{task}-{agent}"
                rewards = sorted(job.rglob("verifier/reward.json"))
                invalid = sorted(job.rglob("verifier/reward.invalid.json"))
                if not rewards and len(invalid) == 1:
                    dest = output / "evidence" / task / agent
                    dest.mkdir(parents=True, exist_ok=True)
                    evidence = {}
                    for artifact_name in ("reward.invalid.json", "assessment.json", "verification.json"):
                        file = invalid[0].parent / artifact_name
                        if file.is_file():
                            shutil.copyfile(file, dest / artifact_name)
                            evidence[artifact_name] = digest(file)
                    row["trials"][agent] = {"status": "withheld", "expected": expected,
                                            "evidence_sha256": evidence}
                    continue
                if len(rewards) != 1:
                    row["trials"][agent] = {"status": "no_unique_verifier_artifact", "expected": expected}
                    continue
                verifier = rewards[0].parent
                reward = json.loads(rewards[0].read_text())
                dest = output / "evidence" / task / agent
                dest.mkdir(parents=True, exist_ok=True)
                evidence = {}
                (dest / "reward.invalid.json").unlink(missing_ok=True)
                for artifact_name in ("reward.json", "assessment.json", "verification.json"):
                    file = verifier / artifact_name
                    if file.is_file():
                        shutil.copyfile(file, dest / file.name)
                        evidence[file.name] = digest(file)
                world = verifier.parent / "artifacts" / "world" / "evidence.json"
                if world.is_file():
                    shutil.copyfile(world, dest / "world-evidence.json")
                    evidence["world-evidence.json"] = digest(world)
                if agent == "oracle":
                    transcript = verifier.parent / "agent" / "oracle.txt"
                    if transcript.is_file():
                        shutil.copyfile(transcript, dest / "oracle.txt")
                        evidence["oracle.txt"] = digest(transcript)
                    solution = official_task / "solution"
                    requests = [json.loads(file.read_text())
                                for file in sorted(solution.glob("call-*.json"),
                                                   key=lambda path: int(path.stem.split("-")[-1]))]
                    (dest / "oracle_requests.json").write_text(json.dumps(requests, indent=2) + "\n")
                    evidence["oracle_requests.json"] = digest(dest / "oracle_requests.json")
                row["trials"][agent] = {"status": "scored", "reward": reward["reward"],
                                        "expected": expected, "evidence_sha256": evidence}
            row["baseline_status"] = ("reward_controls_pass"
                                      if all(x.get("reward") == x["expected"] for x in row["trials"].values())
                                      else "pending_or_unqualified")
            rows.append(row)
    schemas = {}
    for endpoint in ("github", "gitlab", "argocd", "vercel"):
        path = checkout / "servers" / "snapshots" / f"{endpoint}.json"
        snapshot = json.loads(path.read_text())
        schemas[endpoint] = {"upstream_snapshot_sha256": digest(path),
                             "tools": len(snapshot["tools"])}
    result = {"upstream": "OpenRouterTeam/tool-bench", "revision": PIN, "tasks": rows,
              "oracle_origin": "official_scripted_mcp_calls", "upstream_mcp_schemas": schemas,
              "runtime": {"harbor": "0.23.0",
                          "mcp": {"github": "2.0.3", "gitlab": "2.3.16", "argocd": "0.9.0",
                                  "vercel": "pinned_upstream_replica"},
                          "build": "pinned_host_compiled_rust_repacked_in_local_images"}}
    (output / "campaign.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    collect(args.checkout.resolve(), args.campaign.resolve(), args.output)
