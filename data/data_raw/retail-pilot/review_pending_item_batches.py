"""Check variant fidelity for screened multi-item, single-order modification baselines."""
import json
import sys
from pathlib import Path

from tau2.domains.retail.environment import get_tasks

from prepare_baselines import dump, new_env
from qualify_expansion import validate_selection
from verify_scoped_s4 import probe


def review(task, candidate, entry):
    args = entry["call"]["arguments"]
    messages = candidate["messages"][:entry["write"]]
    env = new_env(task, messages)
    order = env.tools.db.orders[args["order_id"]]
    original = {item.item_id: item for item in order.items}
    expected = {
        new: env.tools.db.products[original[old].product_id].variants[new]
        for old, new in zip(args["item_ids"], args["new_item_ids"])
    }
    try:
        validate_selection(candidate)
        gate = "PASSED"
    except (ValueError, AssertionError, KeyError, TypeError, StopIteration) as error:
        gate = str(error)
    branch, = probe(task, messages, [(candidate["messages"][entry["write"]], {})])
    mismatches = []
    if branch["tool_success"]:
        output = json.loads(branch["messages"][-1]["content"])
        for item in output["items"]:
            want = expected.get(item["item_id"])
            if want and (item["price"] != want.price or item["options"] != want.options):
                mismatches.append({"item_id": item["item_id"], "expected_price": want.price,
                                   "actual_price": item["price"], "expected_options": want.options,
                                   "actual_options": item["options"]})
    return {"mother_task_id": f"retail_{task.id}", "source": candidate["source"],
            "archive_score": candidate["archive_score"], "qualification_gate": gate,
            "tool_success": branch["tool_success"], "variant_mismatches": mismatches,
            "result": "REVIEW_BASELINE"}


def main(folder):
    tasks = {task.id: task for task in get_tasks(None)}
    results = []
    for path in sorted(folder.glob("retail_*.json")):
        for candidate in json.loads(path.read_text()):
            for entry in candidate["evidence"]:
                call = entry["call"]
                if call["name"] == "modify_pending_order_items" and len(call["arguments"]["item_ids"]) > 1:
                    results.append(review(tasks[path.stem.removeprefix("retail_")], candidate, entry))
    dump("s4_pending_item_batches_review.json", results)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
