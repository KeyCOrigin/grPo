"""Validate screened Retail baselines against policy evidence and pinned simulator state."""
import json
import re
import sys
from collections import Counter
from pathlib import Path

from tau2.domains.retail.environment import get_environment, get_tasks
from tau2.evaluator.evaluator_env import EnvironmentEvaluator
from tau2.evaluator.evaluator_communicate import CommunicateEvaluator
from tau2.evaluator.evaluator_action import ActionEvaluator
from tau2.data_model.tasks import RewardType

from prepare_baselines import COMMIT, MESSAGES, ROOT, dump, new_env
from screen_expansion import IDENTITY, PREFIXES, text


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def decode(message):
    value = message.get("content")
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return value


def clarify_payment(args, row, profile, context):
    payment = args["payment_method_id"]
    old = row["payment_history"][0]["payment_method_id"]
    kind, _, suffix = payment.rpartition("_")
    explicit = payment.casefold() in context or suffix[-4:] in context
    if profile:
        card = profile.get("payment_methods", {}).get(payment, {})
        last_four = card.get("last_four", "")
        explicit |= bool(last_four and last_four in context)
    original = payment == old and bool(re.search(r"original|same (payment|gift card)", context))
    if profile:
        payment_types = profile.get("payment_methods", {})
        common = {"credit_card": ("visa", "mastercard", "amex"), "paypal": ("paypal",), "gift_card": ("gift card",)}
        descriptions = common.get(kind, ())
        marker = next((word for word in descriptions if word in context), None)
        if marker in ("paypal", "gift card"):
            explicit |= sum(key.startswith(kind + "_") for key in payment_types) == 1 and payment in payment_types
        elif marker:
            brand = payment_types.get(payment, {}).get("brand", "").casefold()
            explicit |= brand == marker and sum(
                v.get("brand", "").casefold() == marker for v in payment_types.values()) == 1
    require(explicit or original, "PAYMENT_METHOD_NOT_IDENTIFIABLE_IN_CONFIRMATION")


def item_described(item_id, source_items, context):
    if item_id in context:
        return True
    item = next(item for item in source_items if item["item_id"] == item_id)
    name = item["name"].casefold()
    same_name = sum(i["name"].casefold() == name for i in source_items)
    return name in context and same_name == 1


def validate_selection(candidate):
    messages = candidate["messages"]
    writes = {record["write"]: record for record in candidate["evidence"]}
    order_reads, products = {}, {}
    order_history = set()
    owner, profile = None, None
    auth_calls = 0
    for i, message in enumerate(messages):
        for call in message.get("tool_calls") or []:
            name, args = call["name"], call["arguments"]
            require(i + 1 < len(messages) and messages[i + 1]["role"] == "tool", "MISSING_TOOL_REPLY")
            result = decode(messages[i + 1])
            user_input = " ".join(text(m).casefold() for m in messages[:i] if m["role"] == "user")
            if name in IDENTITY:
                auth_calls += 1
                require(all(str(v).casefold() in user_input for v in args.values()), "UNSUPPORTED_AUTH_ARGUMENT")
                if isinstance(result, str) and "error" not in result.casefold() and "not found" not in result.casefold():
                    require(owner is None or owner == result, "MULTIPLE_AUTHENTICATED_USERS")
                    owner = result
                continue
            require(owner is not None, "TOOL_EXPOSES_DATA_BEFORE_AUTH")
            if name == "get_order_details" and isinstance(result, dict):
                require(result.get("user_id") == owner, "READ_OTHER_USERS_ORDER")
                order_reads[result["order_id"]] = (i, result)
                order_history.add(result["order_id"])
            elif name == "get_user_details" and isinstance(result, dict):
                require(args["user_id"] == owner and result.get("user_id") == owner, "READ_OTHER_USERS_PROFILE")
                profile = result
            elif name == "get_product_details" and isinstance(result, dict):
                products[result["product_id"]] = result
            elif name.startswith(PREFIXES):
                require(i in writes and isinstance(result, dict), "UNSUCCESSFUL_WRITE")
                entry = writes[i]
                proposal = text(messages[entry["proposal"]]).casefold()
                confirmation = text(messages[entry["confirmation"]]).casefold()
                context = proposal + " " + confirmation
                if "order_id" not in args:
                    require(name == "modify_user_address" and args["user_id"] == owner, "WRITES_OTHER_USERS_PROFILE")
                    require("address" in proposal and all(
                        str(args[k]).casefold() in context for k in ("address1", "zip")), "PROFILE_ADDRESS_DETAILS_NOT_CONFIRMED")
                    continue
                order = args["order_id"]
                require(order in order_reads, "ORDER_STATUS_NOT_READ_BEFORE_WRITE")
                read_index, row = order_reads[order]
                entry["order_read"] = read_index
                entry["before_status"] = row["status"]
                explicit_order = order.removeprefix("#").casefold() in context
                # Anaphora is grounded when the conversation has inspected exactly one order.
                confirmed_order_ids = set(re.findall(r"\bw\d{6,}\b", context))
                implicit_order = order_history == {order} and not confirmed_order_ids
                require(explicit_order or implicit_order, "ORDER_ID_NOT_IN_ACTION_CONFIRMATION")
                status = "delivered" if name.startswith(("return_", "exchange_")) else "pending"
                require(row["status"] == status, "WRONG_PRE_WRITE_STATUS")
                if name == "cancel_pending_order":
                    require(args["reason"] in {"ordered by mistake", "no longer needed"}
                            and args["reason"] in context and "cancel" in proposal, "CANCELLATION_REASON_NOT_AUTHORIZED")
                if name == "modify_pending_order_address":
                    require("address" in proposal and all(str(args[k]).casefold() in context
                                                               for k in ("address1", "zip", "address2")),
                            "SHIPPING_ADDRESS_DETAILS_NOT_CONFIRMED")
                if "payment_method_id" in args:
                    clarify_payment(args, row, profile, context)
                if "item_ids" in args:
                    require(all(item_described(item, row["items"], context) for item in args["item_ids"]),
                            "ORIGINAL_ITEMS_NOT_IDENTIFIED")
                if name.startswith("return_"):
                    require("return" in proposal, "RETURN_NOT_PROPOSED")
                if "new_item_ids" in args:
                    complete_batch = re.search(
                        r"\bonly items?\b|\bno (?:other|additional) (?:items?|changes?|replacements?)\b|"
                        r"\ball (?:of the |the )?(?:items?|changes?)\b|\bany other items\b|"
                        r"\b(?:any|anything) (?:other items?|else) (?:to |you (?:want|wish) to )?"
                        r"(?:change|modify|exchange|replace)\b",
                        context,
                    )
                    require(complete_batch, "ONCE_ONLY_SCOPE_NOT_CONFIRMED")
                    for old, new in zip(args["item_ids"], args["new_item_ids"]):
                        item = next((item for item in row["items"] if item["item_id"] == old), None)
                        require(item is not None and item["product_id"] in products, "REPLACEMENT_AVAILABILITY_NOT_CHECKED")
                        variant = products[item["product_id"]].get("variants", {}).get(new)
                        require(variant is not None and variant["available"] and new != old, "REPLACEMENT_INVALID")
                        options = [str(value).casefold() for value in variant["options"].values()]
                        require(new in context or all(value in context for value in options), "REPLACEMENT_VARIANT_NOT_CONFIRMED")
                if name != "cancel_pending_order" and result.get("user_id") == owner and result.get("status") == "pending":
                    order_reads[order] = (i, result)
                else:
                    order_reads.pop(order)
            elif name == "transfer_to_human_agents":
                require(i + 2 < len(messages) and "YOU ARE BEING TRANSFERRED TO A HUMAN AGENT" in text(messages[i+2]),
                        "TRANSFER_NOTICE_MISSING")
    require(auth_calls > 0, "NO_AUTHENTICATION")


def main():
    candidates = Path(sys.argv[1])
    scope = json.loads((ROOT / "scope.json").read_text())
    pilot = {row["task_id"] for row in scope["pilot"]}
    tasks = {f"retail_{task.id}": task for task in get_tasks(None)}
    qualifications = {}
    for key in scope["filtering_task_ids"]:
        if key in pilot:
            continue
        traces = json.loads((candidates / f"{key}.json").read_text())
        outcomes = []
        qualifications[key] = {"status": "REVIEW", "candidate_outcomes": outcomes}
        for candidate in sorted(traces, key=lambda record: (record.get("archive_score", 1) != 1, len(record["messages"]))):
            outcome = {"source": candidate["source"]}
            outcomes.append(outcome)
            try:
                validate_selection(candidate)
                task = tasks[key]
                messages = candidate["messages"]
                last = new_env(task, messages)
                first = new_env(task, [])
                reward = EnvironmentEvaluator.calculate_reward(get_environment, task, MESSAGES.validate_python(messages))
                require(reward.db_check.db_match and all(c.met for c in reward.env_assertions or []), "STATE_MISMATCH")
                require(first.get_db_hash() != last.get_db_hash(), "NO_STATE_CHANGE")
                if candidate.get("archive_score", 1) != 1:
                    trajectory = MESSAGES.validate_python(messages)
                    basis = set(task.evaluation_criteria.reward_basis)
                    require(not task.evaluation_criteria.nl_assertions and RewardType.NL_ASSERTION not in basis,
                            "LOW_SCORE_NATURAL_LANGUAGE_GOAL_NEEDS_REVIEW")
                    if RewardType.ACTION in basis:
                        require(ActionEvaluator.calculate_reward(task, trajectory).reward == 1,
                                "LOW_SCORE_ACTION_CRITERION_FAILED")
                    require(CommunicateEvaluator.calculate_reward(task, trajectory).reward == 1,
                            "LOW_SCORE_COMMUNICATION_CRITERION_FAILED")
            except (ValueError, AssertionError, KeyError, TypeError, StopIteration) as error:
                outcome["result"] = str(error) or "REPLAY_ASSERTION_FAILED"
                if "\n" in outcome["result"]:
                    outcome["result"] = "REPLAY_ERROR"
                    outcome["detail"] = str(error)
                continue
            outcome["result"] = "BASELINE_CANDIDATE_REPLAYED"
            trace_ref = f"expansion_baselines/{key}.json"
            dump(trace_ref, candidate | {"task_id": key, "commit": COMMIT,
                  "before_hash": first.get_db_hash(), "after_hash": last.get_db_hash(),
                  "qualification": "policy_evidence_gates_and_full_state_replay"})
            qualifications[key].update(status="BASELINE_CANDIDATE_REPLAYED", baseline_trace_ref=trace_ref)
            break
        print(key, qualifications[key]["status"], dict(Counter(row["result"] for row in outcomes)), flush=True)
    dump("expansion_qualifications.json", qualifications)


if __name__ == "__main__":
    main()
