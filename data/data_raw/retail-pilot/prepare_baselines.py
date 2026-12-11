"""Lock the current Retail Filtering split and verify ten archived write traces."""
import csv
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

from pydantic import TypeAdapter
from tau2.data_model.message import Message
from tau2.domains.retail.environment import get_environment, get_tasks
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

ROOT = Path(__file__).resolve().parent
COMMIT = "0f9eac1c1a376a411ad807bd974555055f08e6c5"
REVISION = "07264f1d253a618fc20966670eddc44246212916"
MESSAGES = TypeAdapter(list[Message])
WRITE = {"cancel_pending_order", "modify_pending_order_address",
         "modify_pending_order_payment", "modify_pending_order_items"}
PICKS = {
    "15": ("o3-high", 16), "17": ("gpt-4.1-mini", 116), "40": ("gpt-4o-20240806", 195),
    "44": ("o3-high", 44), "56": ("o3-high", 58), "61": ("o3-high", 57),
    "66": ("gpt-4.1", 233), "69": ("o4-mini-high", 180),
    "88": ("Kimi-K2-Instruct", 247), "90": ("o3-high", 91),
}


def dump(relative, data):
    path = ROOT / relative
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def normalized(messages):
    history = []
    pending = []
    for original in messages:
        message = {k: v for k, v in original.items() if k != "turn_idx"}
        if message["role"] == "system":
            continue
        if message["role"] == "tool":
            call = pending.pop(0)
            message.update(id=call["id"], requestor=call["requestor"])
        else:
            assert not pending
            pending = list(message.get("tool_calls") or [])
            assert len(pending) <= 1 and not (pending and (message.get("content") or "").strip())
        history.append(message)
    assert not pending
    return history


def new_env(task, messages):
    env = get_environment()
    initial = task.initial_state
    env.set_state(initial.initialization_data if initial else None,
                  initial.initialization_actions if initial else None,
                  MESSAGES.validate_python(messages))
    return env


def verify(task, raw):
    messages = normalized(raw["messages"])
    calls = [(i, call) for i, message in enumerate(messages)
             for call in message.get("tool_calls") or []]
    writes = [(i, c) for i, c in calls if c["name"].startswith(("cancel", "modify", "return", "exchange"))]
    assert len(writes) == 1
    index, call = writes[0]
    name, args = call["name"], call["arguments"]
    assert name in WRITE
    assert messages[index-1]["role"] == "user" and re.match(r"yes\b", messages[index-1]["content"], re.I)
    assert messages[index-2]["role"] == "assistant" and "confirm" in messages[index-2]["content"].lower()
    expected_order = args["order_id"]
    auth_index, auth = calls[0]
    assert auth["name"] in {"find_user_id_by_email", "find_user_id_by_name_zip"}
    user_input = " ".join(m.get("content") or "" for m in messages[:auth_index] if m["role"] == "user").casefold()
    for value in auth["arguments"].values():
        assert value.casefold() in user_input
    before_env = new_env(task, messages[:index])
    after_env = new_env(task, messages)
    before = before_env.tools.db.orders[expected_order]
    after = after_env.tools.db.orders[expected_order]
    assert before.status == "pending" and before.user_id in messages[auth_index + 1]["content"]
    readings = [i for i, c in calls if i < index and c["name"] == "get_order_details"
                and c["arguments"]["order_id"] == expected_order]
    assert readings and json.loads(messages[readings[-1] + 1]["content"])["status"] == "pending"
    assert all(json.loads(messages[i+1]["content"])["user_id"] == before.user_id
               for i, c in calls if c["name"] == "get_order_details")
    assert set(before_env.tools.db.orders) == set(after_env.tools.db.orders)
    assert [key for key in before_env.tools.db.orders
            if before_env.tools.db.orders[key] != after_env.tools.db.orders[key]] == [expected_order]
    assert before_env.get_db_hash() != after_env.get_db_hash()
    proposal = messages[index-2]["content"].casefold()
    if name == "cancel_pending_order":
        assert after.status == "cancelled" and after.cancel_reason == args["reason"]
        assert expected_order.casefold() in proposal and args["reason"] in proposal
        assert [(p.payment_method_id, p.amount) for p in after.payment_history if p.transaction_type == "refund"] == [
            (p.payment_method_id, p.amount) for p in before.payment_history]
    elif name == "modify_pending_order_address":
        assert after.status == "pending" and before.address != after.address
        assert all(str(v).casefold() in proposal for k, v in args.items() if k != "order_id")
        assert after.address.model_dump() == {k: v for k, v in args.items() if k != "order_id"}
    elif name == "modify_pending_order_payment":
        assert after.status == "pending" and "visa" in proposal and "8902" in proposal
        assert after.payment_history[-2].payment_method_id == args["payment_method_id"]
        assert after.payment_history[-1].payment_method_id == before.payment_history[0].payment_method_id
        assert args["payment_method_id"] in before_env.tools.db.users[before.user_id].payment_methods
    else:
        assert re.search(r"only item|no other items|all items|any other items", proposal + " " + messages[index-1]["content"].casefold())
        assert all(number in proposal for number in args["item_ids"] + args["new_item_ids"])
        assert set(args["new_item_ids"]) <= {item.item_id for item in after.items}
        for old_id, new_id in zip(args["item_ids"], args["new_item_ids"]):
            original = next(item for item in before.items if item.item_id == old_id)
            product = before_env.tools.db.products[original.product_id]
            assert product.variants[new_id].available and old_id != new_id
        assert args["payment_method_id"] in before_env.tools.db.users[before.user_id].payment_methods
    checked = EnvironmentEvaluator.calculate_reward(get_environment, task, MESSAGES.validate_python(messages))
    assert checked.db_check.db_match and all(c.met for c in checked.env_assertions or [])
    pending = [key for key, value in before_env.tools.db.orders.items()
               if value.user_id == before.user_id and value.status == "pending"]
    return {"messages": messages, "write_index": index, "order_read_index": readings[-1],
            "auth_index": auth_index, "call": call, "legal_success": True,
            "before_order": before.model_dump(mode="json"), "after_order": after.model_dump(mode="json"),
            "before_hash": before_env.get_db_hash(), "after_hash": after_env.get_db_hash(),
            "pending_orders_for_user": pending}


def main():
    source, archives, index = map(Path, sys.argv[1:4])
    head = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    assert head == COMMIT
    task_path = source / "tau2-bench/data/tau2/domains/retail/tasks.json"
    policy = task_path.with_name("policy.md")
    exclude_path = source / "tau2-bench/tau2bench_filtering_ids.csv"
    scorer = source / "compute_split_scores.py"
    assert '"tau2-bench": "tau2-bench/tau2bench_filtering_ids.csv"' in scorer.read_text()
    excluded = {r["task_id"] for r in csv.DictReader(exclude_path.open()) if r["task_id"].startswith("retail_")}
    tasks = {task.id: task for task in get_tasks(None)}
    keep = [f"retail_{key}" for key in tasks if f"retail_{key}" not in excluded]
    assert len(keep) == 95 and len(PICKS) == 10 and all(f"retail_{key}" in keep for key in PICKS)
    current = json.loads(index.read_text())
    assert current["sha"] == REVISION
    inventory = {item["rfilename"]: item for item in current["siblings"]}
    locked = []
    for key, (model, line) in PICKS.items():
        filename = f"{model}.jsonl"
        path = archives / filename
        digest = sha(path)
        assert path.stat().st_size == inventory[filename]["size"]
        if inventory[filename].get("lfs"):
            assert inventory[filename]["lfs"]["sha256"] == digest
        with path.open() as stream:
            raw = next(json.loads(text) for n, text in enumerate(stream, 1) if n == line)
        assert str(raw["meta"]["id"]).removeprefix("retail_") == key and raw["task_name"] == "retail"
        result = verify(tasks[key], raw)
        result.update(task_id=f"retail_{key}", commit=COMMIT, dataset_revision=REVISION,
                      source_file=filename, source_line=line, source_sha256=digest)
        dest = f"baselines/retail_{key}.json"
        dump(dest, result)
        locked.append({"task_id": f"retail_{key}", "write_tool": result["call"]["name"], "baseline_trace_ref": dest})
        print(key, result["call"]["name"], result["pending_orders_for_user"], flush=True)
    dump("scope.json", {
        "repository": "https://github.com/Agent-Suite/AgentSuite",
        "commit": COMMIT, "trajectory_dataset": "AgentSuite/tau2-bench-trajectories", "dataset_revision": REVISION,
        "filtering_source": str(exclude_path.relative_to(source)), "filtering_sha256": sha(exclude_path),
        "scorer_source": str(scorer.relative_to(source)), "scorer_sha256": sha(scorer),
        "task_sha256": sha(task_path), "policy_sha256": sha(policy), "db_sha256": sha(task_path.with_name("db.json")),
        "filtering_task_ids": sorted(keep, key=lambda key: int(key.split("_")[1])),
        "filtering_excluded_ids": sorted(excluded), "pilot": locked,
    })


if __name__ == "__main__":
    main()
