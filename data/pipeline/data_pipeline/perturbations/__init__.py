"""Deterministic native perturbation operators."""

OPERATORS = {}


def register(category, operator):
    if category in OPERATORS:
        raise ValueError(f"Operator already registered for {category}")
    OPERATORS[category] = operator
