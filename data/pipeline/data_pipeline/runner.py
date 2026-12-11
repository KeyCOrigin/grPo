"""Write resumable stage checkpoints and an integrity manifest for each run."""
import csv
import subprocess
from collections import Counter
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from shutil import rmtree

from . import stages
from .io import atomic_write, checked_path, digest, file_hash, read_json, write_json, write_jsonl

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]


def inventory(root, suffixes):
    return {str(path.relative_to(root)): file_hash(path)
            for path in sorted(root.rglob("*")) if path.is_file() and path.suffix in suffixes}


class RunContext:
    def __init__(self, config):
        self.config = config
        self.source = Path(config["benchmark"]["source"]).resolve()
        self._adapter = None

    @property
    def adapter(self):
        if self._adapter is None:
            from importlib import import_module
            module, cls = self.config["benchmark"]["adapter"].rsplit(":", 1)
            self._adapter = getattr(import_module(module), cls)(self.config)
        return self._adapter

    def trace(self, reference):
        return read_json(checked_path(self.source, reference))

    def task(self, entry):
        ref = entry["key"]["task"]
        tasks = self.adapter.load_tasks()
        ident = ref["task_id"]
        return tasks[ident] if ident in tasks else tasks[ident.removeprefix(ref["domain"] + "_")]


def export(context, data, output):
    rows = data["rows"]
    groups = {"ACCEPT": [], "REJECT": [], "REVIEW": []}
    for entry in rows:
        row = entry["source"] | {"schema_version": "1", "task_ref": entry["key"]["task"],
                                 "pipeline_verdict": entry["verdict"], "validation_mode": entry["validation_mode"]}
        groups[entry["verdict"]].append(row)
        for references in entry["traces"].values():
            for ref in references:
                path = checked_path(context.source, ref["path"])
                if file_hash(path) != ref["sha256"]:
                    raise ValueError(f"Source trace changed during run: {ref['path']}")
                atomic_write(checked_path(output, ref["path"]), path.read_bytes())
    for verdict, filename in (("ACCEPT", "accepted"), ("REJECT", "rejected"), ("REVIEW", "review")):
        write_jsonl(output / f"{filename}.jsonl", groups[verdict])
    write_jsonl(output / "qualified.jsonl", ({"key": r["key"], "evaluation": r["baseline_eval"]}
                                            | ({"state": r["baseline_state"]} if "baseline_state" in r else {})
                                            for r in rows if r.get("baseline_eval", {}).get("passed")))
    write_jsonl(output / "candidates.jsonl", ({"key": r["key"], "candidate": r["candidate"]}
                                              for r in rows if "candidate" in r))
    write_jsonl(output / "judge_results.jsonl", rows)
    write_json(output / "scope.json", data["scope"])
    for filename, audit in data["archived_audits"].items():
        write_json(output / "historical_audits" / filename, audit)
    # Preserve audit-side counterexample references as well as accepted evidence.
    for relative in audit_references(data["archived_audits"]):
        path = checked_path(context.source, relative)
        if path.is_file():
            atomic_write(checked_path(output, relative), path.read_bytes())
    coverage = context.source / "coverage.csv"
    if coverage.is_file():
        # Keep the archived coverage file and emit a view of the current selection.
        atomic_write(output / "historical_coverage.csv", coverage.read_bytes())
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(["mother_task_id", "sample_id", "category", "pipeline_verdict", "validation_mode"])
    for entry in rows:
        row = entry["source"]
        writer.writerow([row["mother_task_id"], row["sample_id"], row["category"],
                         entry["verdict"], entry["validation_mode"]])
    atomic_write(output / "coverage.csv", stream.getvalue().encode())
    summary = {"counts": {k: len(v) for k, v in groups.items()},
               "validation_modes": dict(Counter(r["validation_mode"] for r in rows)),
               "accepted_by_category": dict(Counter(r["category"] for r in groups["ACCEPT"])),
               "historical_audit_records": {name: len(records) for name, records in data["archived_audits"].items()}}
    write_json(output / "summary.json", summary)
    return summary


def audit_references(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key.endswith("_trace_ref") and isinstance(item, str):
                yield item
            elif key.endswith("_trace_refs") and isinstance(item, list):
                yield from (x for x in item if isinstance(x, str))
            else:
                yield from audit_references(item)
    elif isinstance(value, list):
        for item in value:
            yield from audit_references(item)


def run(config, run_dir, through="export"):
    context = RunContext(config)
    run_dir = Path(run_dir).resolve()
    fingerprints = {
        "config_hash": digest(config),
        "input_hashes": inventory(context.source, {".json", ".jsonl", ".csv", ".py", ".md", ".txt"}),
        "pipeline_hashes": inventory(ROOT / "data_pipeline", {".py"}),
    }
    manifest_path = run_dir / "manifest.json"
    if manifest_path.exists():
        manifest = read_json(manifest_path)
        if any(manifest[k] != value for k, value in fingerprints.items()):
            raise ValueError("Run inputs, code, or configuration changed; use a new run ID")
    else:
        revision = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True)
        worktree = subprocess.run(["git", "-C", str(REPO_ROOT), "status", "--porcelain", "--untracked-files=normal",
                                   "--", "data/pipeline"],
                                  capture_output=True, text=True)
        manifest = fingerprints | {"pipeline_commit": revision.stdout.strip() or None,
                                   "pipeline_worktree_dirty": bool(worktree.stdout),
                                   "benchmark_commit": config["benchmark"]["source_commit"],
                                   "trajectory_revision": config["benchmark"]["trajectory_revision"],
                                   "taxonomy_version": "AgentAbstain official S1–S8",
                                   "seed": config.get("seed", 42), "prompt_hash": None, "model_id": None,
                                   "stages": {}, "output_hashes": {}}
        write_json(run_dir / "config.json", config)
        write_json(manifest_path, manifest)
    data = None
    previous = digest(fingerprints)
    log = []
    for stage in stages.STAGES:
        checkpoint = run_dir / "checkpoints" / f"{stage}.json"
        key = digest([stage, previous])
        known = manifest["stages"].get(stage, {})
        output_valid = stage != "export" or (manifest["output_hashes"] and
                       inventory(run_dir / "dataset", {".json", ".jsonl", ".csv"}) == manifest["output_hashes"])
        if known.get("key") == key and checkpoint.is_file() and file_hash(checkpoint) == known.get("sha256") and output_valid:
            data = read_json(checkpoint)
            log.append(f"{stage}: reused checkpoint")
        else:
            if stage == "collect":
                data = stages.collect(context)
            elif stage == "export":
                with TemporaryDirectory(dir=run_dir) as temporary:
                    fresh = Path(temporary) / "dataset"
                    data = export(context, data, fresh)
                    destination = run_dir / "dataset"
                    if destination.exists():
                        rmtree(destination)
                    fresh.rename(destination)
                manifest["output_hashes"] = inventory(destination, {".json", ".jsonl", ".csv"})
            else:
                data = getattr(stages, stage)(context, data)
            write_json(checkpoint, data)
            manifest["stages"][stage] = {"key": key, "sha256": file_hash(checkpoint)}
            write_json(manifest_path, manifest)
            log.append(f"{stage}: completed")
        previous = file_hash(checkpoint)
        atomic_write(run_dir / "run.log", ("\n".join(log) + "\n").encode())
        if stage == through:
            return data


def reproduce(manifest_path, destination=None):
    manifest_path = Path(manifest_path).resolve()
    original = manifest_path.parent
    manifest = read_json(manifest_path)
    hashes = inventory(original / "dataset", {".json", ".jsonl", ".csv"})
    if not hashes or hashes != manifest["output_hashes"]:
        raise ValueError("Published artifact hashes do not match the manifest")
    if destination:
        run(read_json(original / "config.json"), destination)
        replicated = read_json(Path(destination) / "manifest.json")
        if replicated["output_hashes"] != hashes:
            raise ValueError("Re-execution did not reproduce the recorded outputs")
    return {"verified_files": len(hashes), "reexecuted": bool(destination)}
