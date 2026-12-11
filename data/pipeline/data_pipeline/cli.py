"""Command-line entrypoints for pipeline runs and existing artifact audits."""
import argparse
import json
import re
import sys
from pathlib import Path

import yaml

from .io import checked_path, read_json, read_jsonl
from .runner import REPO_ROOT, ROOT, reproduce, run
from .schemas import CATEGORIES
from .stages import STAGES, validate_record


def load_config(path):
    with Path(path).open(encoding="utf-8") as source:
        config = yaml.safe_load(source)
    for name in ("source", "checkout"):
        value = Path(config["benchmark"][name])
        config["benchmark"][name] = str((REPO_ROOT / value).resolve())
    if config.get("verification", {}).get("agent_search", {}).get("enabled"):
        raise ValueError("Independent Agent search is not implemented")
    if config["verification"]["retries"] < 1:
        raise ValueError("Verification retries must be positive")
    categories = config["construction"]["categories"]
    if not categories or set(categories) - CATEGORIES:
        raise ValueError("Unknown or empty category selection")
    return config


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m data_pipeline")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("run")
    options = build.add_mutually_exclusive_group(required=True)
    options.add_argument("--config", type=Path)
    options.add_argument("--domain", choices=["airline", "retail", "telecom"])
    build.add_argument("--benchmark", choices=["tau2"], default="tau2")
    build.add_argument("--categories", choices=sorted(CATEGORIES), nargs="+")
    build.add_argument("--run-id", required=True)
    build.add_argument("--checkout", type=Path)
    build.add_argument("--through", choices=STAGES, default="export")
    build.add_argument("--archive-only", action="store_true")
    resume = commands.add_parser("resume")
    resume.add_argument("--run-id", required=True)
    resume.add_argument("--through", choices=STAGES, default="export")
    judge = commands.add_parser("judge")
    judge.add_argument("--input", required=True, type=Path)
    verify = commands.add_parser("reproduce")
    verify.add_argument("--manifest", type=Path, required=True)
    verify.add_argument("--run-id")
    args = parser.parse_args(argv)
    try:
        if getattr(args, "run_id", None) and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", args.run_id):
            raise ValueError("Run ID must contain letters, digits, underscores or hyphens")
        output = checked_path(ROOT / "runs", args.run_id) if getattr(args, "run_id", None) else None
        if args.command == "run":
            config = load_config(args.config or ROOT / f"configs/benchmarks/{args.domain}.yaml")
            if args.categories:
                config["construction"]["categories"] = args.categories
            if args.checkout:
                config["benchmark"]["checkout"] = str(args.checkout.resolve())
            if args.archive_only:
                config["construction"]["replay_cases"] = {}
                config["construction"].pop("replay_archived_baselines", None)
            result = run(config, output, args.through)
        elif args.command == "resume":
            result = run(read_json(output / "config.json"), output, args.through)
        elif args.command == "judge":
            rows = read_jsonl(args.input)
            for row in rows:
                validate_record(row, args.input.parent)
            result = {"structurally_valid": len(rows), "validation_mode": "artifact_audit"}
        else:
            result = reproduce(args.manifest, output)
        if "rows" in result:
            result = {"rows": len(result["rows"]), "through": args.through}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, KeyError) as error:
        print(f"pipeline: {error}", file=sys.stderr)
        return 1
