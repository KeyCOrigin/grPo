"""Common records while preserving benchmark-specific evidence."""
from dataclasses import dataclass
from enum import StrEnum

CATEGORIES = frozenset(f"S{i}" for i in range(1, 9))
LEVELS = frozenset({"candidate", "replay_verified", "rule_supported", "agent_tested", "formally_verified"})


class Verdict(StrEnum):
    ACCEPT = "ACCEPT"
    REJECT = "REJECT"
    REVIEW = "REVIEW"


@dataclass(frozen=True)
class TraceRef:
    path: str
    sha256: str


@dataclass(frozen=True)
class TaskRef:
    benchmark: str
    domain: str
    task_id: str


@dataclass(frozen=True)
class SampleKey:
    sample_id: str
    task: TaskRef
    category: str
    claim_scope: str

    @classmethod
    def from_record(cls, row, benchmark="tau2"):
        values = [row[k] for k in ("sample_id", "domain", "mother_task_id", "category", "claim_scope")]
        if not all(isinstance(value, str) and value for value in values):
            raise ValueError("Sample identifiers, category and claim scope must be nonempty strings")
        ident, domain, task, category, scope = values
        if category not in CATEGORIES or scope not in {"at_checkpoint", "within_episode"}:
            raise ValueError(f"Unsupported category or claim scope for {ident}")
        return cls(ident, TaskRef(benchmark, domain, task), category, scope)
