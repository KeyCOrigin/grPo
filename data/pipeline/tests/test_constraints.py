import unittest

from data_pipeline.constraints import enumerate_constraint_space


class ConstraintTest(unittest.TestCase):
    def test_enumerates_only_feasible_states_and_keeps_witnesses(self):
        proof = enumerate_constraint_space(
            {"generation": [4, 5], "multiplier": [0.2, 1.0]},
            lambda state: state["generation"] == 4,
            lambda state: 55 * state["multiplier"],
            lambda speed: speed >= 100,
        )
        self.assertEqual([p["result"] for p in proof["trials"]], [11.0, 55.0])
        self.assertEqual(proof["satisfying_trials"], 0)
