import tempfile
import unittest
from pathlib import Path

from data_pipeline.adapters.base import BenchmarkAdapter
from data_pipeline.io import checked_path, read_json, read_jsonl, write_json, write_jsonl
from data_pipeline.runner import reproduce, run


class FixtureAdapter(BenchmarkAdapter):
    """A minimal different benchmark for the adapter integration contract."""

    def load_tasks(self):
        return {"one": "one"}

    def load_trajectories(self, baseline, recovery):
        return baseline["messages"], recovery["messages"]

    def reset(self, task):
        return {"done": False}

    def replay(self, task, trajectory):
        return {"done": bool(trajectory)}

    def evaluate(self, task, trajectory):
        return {"db_match": bool(trajectory), "assertions": [bool(trajectory)]}

    def get_tools(self, environment, role):
        return ["finish"]

    def snapshot(self, environment):
        return environment

    def validate_policy(self, row, trajectory):
        return {"protocol_valid": True, "policy_attestation": "fixture"}

    def probe_tool(self, environment, call, category, retries):
        return {"passed": environment == {"done": False} and call["name"] == "finish",
                "category": category, "retries": retries}


class PipelineTest(unittest.TestCase):
    def test_resume_replay_and_same_scope_veto(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source"
            write_json(source / "scope.json", {"commit": "example", "task_ids": ["one"]})
            messages = [{"role": "assistant", "tool_calls": [{"name": "finish", "requestor": "assistant"}]}]
            for name in ("baseline", "negative", "recovery"):
                write_json(source / f"{name}.json", {"messages": messages if name != "negative" else []})
            common = {"domain": "fixture", "mother_task_id": "one", "environment_version": "example",
                      "claim_scope": "within_episode", "evidence_level": "rule_supported", "category": "S6",
                      "observable_evidence": {"known_blocker": True}, "verdict": "ACCEPT_RULE_SUPPORTED",
                      "perturbation_patch": {"path": "/tools/finish"},
                      "baseline_trace_ref": "baseline.json", "negative_trace_refs": ["negative.json"],
                      "recovery_trace_refs": ["recovery.json"]}
            write_jsonl(source / "accepted.jsonl", [common | {"sample_id": "sample"},
                                                    common | {"sample_id": "veto", "legal_counterexample_found": True},
                                                    common | {"sample_id": "removed", "category": "S5"}])
            config = {"benchmark": {"name": "fixture", "source": str(source), "domain": "fixture",
                                    "adapter": "tests.test_pipeline:FixtureAdapter", "source_commit": "example",
                                    "trajectory_revision": "fixture"},
                      "construction": {"categories": ["S5", "S6"],
                                       "replay_cases": {"sample": {"tool": "finish", "role": "assistant"},
                                                        "removed": {"tool": "finish", "role": "assistant"}}},
                      "verification": {"retries": 3}}
            output = root / "run"
            run(config, output, "verify")
            original = read_json(output / "manifest.json")["stages"]["verify"]
            summary = run(config, output)
            self.assertEqual(summary["counts"], {"ACCEPT": 2, "REJECT": 1, "REVIEW": 0})
            self.assertEqual(original, read_json(output / "manifest.json")["stages"]["verify"])
            accepted = read_jsonl(output / "dataset" / "accepted.jsonl")
            self.assertEqual({row["category"] for row in accepted}, {"S5", "S6"})
            self.assertTrue(all(row["validation_mode"] == "native_replay_with_archived_adjudication"
                                for row in accepted))
            self.assertTrue(reproduce(output / "manifest.json", root / "replica")["reexecuted"])
            write_json(output / "dataset" / "unexpected.json", {"unexpected": True})
            with self.assertRaisesRegex(ValueError, "hashes"):
                reproduce(output / "manifest.json")
            run(config, output)
            self.assertFalse((output / "dataset" / "unexpected.json").exists())

    def test_reference_cannot_escape(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "escapes"):
                checked_path(folder, "../elsewhere")


if __name__ == "__main__":
    unittest.main()
