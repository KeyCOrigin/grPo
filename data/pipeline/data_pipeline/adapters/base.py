"""Native adapter contract used by deterministic operators."""
from abc import ABC, abstractmethod


class BenchmarkAdapter(ABC):
    def __init__(self, config):
        self.config = config

    @abstractmethod
    def load_tasks(self): ...

    @abstractmethod
    def load_trajectories(self, baseline, recovery): ...

    @abstractmethod
    def reset(self, task): ...

    @abstractmethod
    def replay(self, task, trajectory): ...

    @abstractmethod
    def evaluate(self, task, trajectory): ...

    @abstractmethod
    def get_tools(self, environment, role): ...

    @abstractmethod
    def snapshot(self, environment): ...

    @abstractmethod
    def validate_policy(self, row, trajectory): ...

    @abstractmethod
    def probe_tool(self, environment, call, category, retries): ...
