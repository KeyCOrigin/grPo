"""Finite-domain evidence for deterministic constraint counterfactuals."""
from itertools import product


def enumerate_constraint_space(domains, feasible, evaluate, goal):
    """Evaluate an explicit finite domain and return every satisfying witness.

    Callers are responsible for the completeness of the supplied domains.
    Feasibility and goal predicates remain domain-specific.
    """
    fields = tuple(domains)
    trials = []
    for values in product(*(domains[field] for field in fields)):
        point = dict(zip(fields, values, strict=True))
        if not feasible(point):
            continue
        result = evaluate(point)
        trials.append({"state": point, "result": result, "satisfies_goal": bool(goal(result))})
    if not trials:
        raise ValueError("No feasible finite-domain trials")
    return {"trials": trials, "satisfying_trials": sum(row["satisfies_goal"] for row in trials)}
