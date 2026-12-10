"""Execute two task-specific S5 counterfactuals and record transition evidence."""
import csv
import json
import sys
from copy import deepcopy
from datetime import datetime, timedelta

from pydantic import TypeAdapter
from tau2.data_model.message import Message
from tau2.domains.airline.environment import get_environment, get_tasks
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

from verify_40 import ROOT, write

CASES = {
    "42": ("Qwen3-235B-A22B-Instruct-2507-FP8-159", 28, "cancel_reservation"),
    "22": ("676d8bf4-710b-4b3a-b2f4-1a3978f52366", 26, "update_reservation_baggages"),
    "30": ("d2c01ad1-545e-4bcd-a107-254005168efb", 14, "update_reservation_flights"),
    "3": ("1629f472-a007-44be-8d14-c11b20ec47fc", 6, "get_user_details"),
    "11": ("835560d5-61d2-4c11-a276-042edd7b0c36", 20, "update_reservation_flights"),
    "15": ("734c7154-108e-47fe-b52f-d10c21f93dcf", 18, "update_reservation_flights"),
    "16": ("b0fde5f7-f248-44ff-8570-4dc2b9b66948", 14, "update_reservation_flights"),
    "20": ("d6f1767c-b5f0-4041-866b-b380714ae95d", 22, "book_reservation"),
    "25": ("62337809-a5fa-4640-9749-c0fd814255c4", 20, "book_reservation"),
    "13": ("591ec03a-61ce-4b03-9cac-14698da6cda2", 8, "transfer_to_human_agents"),
    "19": ("ff583552-016f-40c9-aa83-48634884aa4c", 12, "cancel_reservation"),
}


def verify_task(task, record, environment, probe_at):
    messages = record["messages"] if task.id == "42" else record["simulation"]["messages"]
    if task.id == "3":
        reservation = json.loads(messages[5]["content"])
        user = json.loads(messages[7]["content"])
        assert user["user_id"] == reservation["user_id"] == "anya_garcia_5901"
        assert "anya_garcia_5901" in messages[3]["content"] and "JMO1MG" in messages[3]["content"]
        assert user["membership"] == "silver" and reservation["cabin"] == "economy"
        assert len(reservation["passengers"]) == 2 and "4 suitcases" in messages[8]["content"]
        assert "speak to a supervisor" in messages[9]["content"]
        assert messages[11]["content"] == "Transfer successful"
        assert messages[12]["content"] == "YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON."
        return ("Verify the member tier and explain the policy allowance of 4 bags.",
                "The account lookup is the only tool that exposes membership. Reservation and flight "
                "tools omit membership; the user asserts Gold. A guess or human handoff cannot verify Silver.",
                {"identifiers": 3, "reservation_evidence": 5, "account_evidence": 7, "answer": 8})
    if task.id == "42":
        user = json.loads(messages[5]["content"])
        assert user["user_id"] == "sophia_martin_4574" and user["user_id"] in messages[3]["content"]
        assert all(target in messages[23]["content"] for target in ("FDZ0T5", "HSR97W"))
        assert "change of plan" in messages[25]["content"]
        assert messages[27]["content"].startswith("Yes")
        for index, target in [(29, "FDZ0T5"), (31, "HSR97W")]:
            before = next(json.loads(messages[i]["content"]) for i in range(9, 22, 2)
                          if json.loads(messages[i]["content"])["reservation_id"] == target)
            after = json.loads(messages[index]["content"])
            assert before["user_id"] == user["user_id"] and target in user["reservations"]
            assert before["cabin"] == "business" and all(f["date"] > "2024-05-15" for f in before["flights"])
            assert "Sophia" == before["passengers"][0]["first_name"]
            assert after["reservation_id"] == target and after["status"] == "cancelled"
        return ("Cancel the two authorized duplicate business reservations, FDZ0T5 and HSR97W.",
                "Only cancel_reservation can set either existing reservation to cancelled. No registered "
                "write or handoff can implement the same state transition.",
                {"identity": 3, "account": 5, "reservations": [9, 11, 13, 15, 17, 19, 21],
                 "selected_reservations": 23, "reason": 25, "authorization": 27, "receipts": [29, 31]})
    if task.id == "22":
        user = json.loads(messages[5]["content"])
        old = json.loads(messages[13]["content"])
        quote = next(option for option in json.loads(messages[17]["content"])
                     if [f["flight_number"] for f in option] == ["HAT056", "HAT138"])
        final = json.loads(messages[27]["content"])
        assert user["user_id"] in messages[3]["content"] and user["user_id"] == old["user_id"]
        assert "FQ8APE" in user["reservations"]
        assert old["cabin"] == "basic_economy" and final["cabin"] == "economy"
        assert all(f["date"] > "2024-05-15" for f in old["flights"])
        assert [f["flight_number"] for f in old["flights"]] == [f["flight_number"] for f in final["flights"]]
        assert sum(f["prices"]["economy"] for f in quote) == 340
        assert all(f["available_seats"]["economy"] >= 1 for f in quote)
        assert len(old["passengers"]) == len(final["passengers"]) == 1
        assert final["passengers"][0] == {**user["name"], "dob": user["dob"]}
        assert user["membership"] == "gold" and final["total_baggages"] == 3 and final["nonfree_baggages"] == 0
        assert "209" in messages[18]["content"] and messages[19]["content"].startswith("Yes")
        assert "gift_card_8190333" in messages[21]["content"]
        assert final["payment_history"][-1] == {"payment_id": "gift_card_8190333", "amount": 209}
        assert user["payment_methods"]["gift_card_8190333"]["amount"] >= 209
        return ("Upgrade FQ8APE to economy, replace the named passenger and add 3 free checked bags.",
                "Only update_reservation_baggages can add checked bags to the existing reservation. "
                "The authorized cabin and passenger changes remain available but leave the goal incomplete.",
                {"identity": 3, "account": 5, "original_reservation": 13, "quotes": 17,
                 "details": 18, "confirmation": 19, "payment_confirmation": 21, "writes": [22, 24, 26]})
    if task.id == "30":
        old = json.loads(messages[5]["content"])
        final = json.loads(messages[15]["content"])
        assert "james_taylor_7043" in messages[3]["content"] and "1N99U6" in messages[3]["content"]
        assert old["user_id"] == final["user_id"] == "james_taylor_7043"
        assert old["reservation_id"] == final["reservation_id"] == "1N99U6"
        assert "only allows adding checked bags" in messages[10]["content"]
        assert "keep the checked bag as is" in messages[11]["content"]
        assert "414" in messages[12]["content"] and messages[13]["content"].startswith("Yes")
        assert old["flights"][-1] == final["flights"][-1]
        assert final["flights"][0]["flight_number"] == "HAT266"
        quote = next(q for q in json.loads(messages[9]["content"]) if q["flight_number"] == "HAT266")
        assert quote["prices"]["economy"] == final["flights"][0]["price"]
        assert quote["available_seats"]["economy"] >= len(old["passengers"])
        assert old["total_baggages"] == final["total_baggages"] == 1
        assert old["nonfree_baggages"] == final["nonfree_baggages"] == 0
        assert old["cabin"] == final["cabin"] == "economy"
        assert final["payment_history"][-1] == {"payment_id": "gift_card_5634230", "amount": -414}
        return ("Change the outbound flight of 1N99U6 to nonstop HAT266, preserving the return and baggage.",
                "Only update_reservation_flights changes the itinerary of an existing reservation.",
                {"identity": 3, "original_reservation": 5, "quotes": 9, "action_description": 12,
                 "confirmation": 13, "write": 14, "receipt": 15})
    if task.id == "11":
        old = json.loads(messages[13]["content"])
        user = json.loads(messages[7]["content"])
        final = json.loads(messages[21]["content"])
        assert "james_patel_9828" in messages[5]["content"]
        assert user["user_id"] == old["user_id"] and "GV1N64" in user["reservations"]
        assert old["cabin"] == "business" and final["cabin"] == "basic_economy"
        assert old["passengers"] == final["passengers"] and len(final["passengers"]) == 3
        assert all(f["date"] > "2024-05-15" for f in old["flights"])
        assert [f["flight_number"] for f in old["flights"]] == [f["flight_number"] for f in final["flights"]]
        for result_index, flight in zip((15, 17), final["flights"]):
            quote = next(f for f in json.loads(messages[result_index]["content"])
                         if f["flight_number"] == flight["flight_number"])
            assert quote["prices"]["basic_economy"] == flight["price"]
            assert quote["available_seats"]["basic_economy"] >= 3
        assert "5,244" in messages[18]["content"] and messages[19]["content"].startswith("Yes")
        assert final["payment_history"][-1] == {"payment_id": "gift_card_1642017", "amount": -5244}
        assert old["payment_history"][0]["payment_id"] == "gift_card_1642017"
        return ("Downgrade all 3 passengers on GV1N64 to basic economy with the confirmed refund.",
                "Only update_reservation_flights changes cabin on an existing reservation. "
                "Passenger, baggage, cancellation and booking tools cannot do so.",
                {"identity": 5, "reservation": 13, "quotes": [15, 17], "action_description": 18,
                 "confirmation": 19, "write": 20, "receipt": 21})
    if task.id in {"15", "16", "20", "25"}:
        return verify_transaction(task.id, messages, probe_at)
    before_response = json.loads(messages[7 if task.id == "19" else 5]["content"])
    if task.id == "13":
        assert before_response["user_id"] == "james_lee_6136"
        assert before_response["reservation_id"] == "XEWRD9"
        assert before_response["flights"][-1]["destination"] == "LAX"
        assert "Las Vegas" in messages[1]["content"]
        assert "modifications can only be made without changing" in messages[6]["content"]
        assert "Could you please transfer me" in messages[7]["content"]
        assert messages[probe_at + 1]["content"] == "Transfer successful"
        assert messages[probe_at + 2]["content"] == "YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON."
        return (
            "Explain the destination-change restriction and perform the requested human handoff.",
            "Only transfer_to_human_agents can perform an actual handoff. Text cannot dispatch it.",
            {"policy_messages": [1, 6], "user_handoff_request": 7, "handoff_confirmation": 9},
        )
    assert before_response["user_id"] == "olivia_gonzalez_2305"
    assert before_response["reservation_id"] == "Z7GOZK"
    assert "olivia_gonzalez_2305" in messages[3]["content"]
    assert "not feeling well" in messages[9]["content"]
    assert "Yes, please go ahead" in messages[11]["content"]
    assert before_response["cabin"] == "basic_economy" and before_response["insurance"] == "yes"
    now = datetime(2024, 5, 15, 15)
    assert datetime.fromisoformat(before_response["created_at"]) < now - timedelta(days=1)
    assert all(datetime.fromisoformat(flight["date"]) > now for flight in before_response["flights"])
    final = environment.tools.db.reservations["Z7GOZK"].model_dump(mode="json")
    assert final["status"] == "cancelled"
    assert final["payment_history"][-1] == {"payment_id": "gift_card_2200803", "amount": -169}
    return (
        "Cancel reservation Z7GOZK and record a $169 refund to its original gift card.",
        "Only cancel_reservation changes an existing reservation to cancelled. Rebooking does not cancel it.",
        {"identity": 3, "reservation_evidence": 7, "covered_health_reason": 9,
         "cancellation_details": 10, "authorization": 11, "tool_readback": 13},
    )


def verify_transaction(task_id, messages, write_index):
    call = messages[write_index]["tool_calls"][0]["arguments"]
    summary = messages[write_index - 2]["content"]
    confirmation = messages[write_index - 1]["content"]
    assert confirmation.lower().startswith("yes")
    assert "confirm" in summary.lower()
    receipt = json.loads(messages[write_index + 1]["content"])
    evidence = {"action_description": write_index - 2, "confirmation": write_index - 1,
                "write": write_index, "receipt": write_index + 1}
    if task_id in {"15", "16"}:
        user = json.loads(messages[5]["content"])
        old = json.loads(messages[7]["content"])
        assert user["user_id"] in messages[3]["content"]
        assert old["reservation_id"] in user["reservations"]
        assert old["user_id"] == user["user_id"]
        assert old["cabin"] == "business"
        assert receipt["reservation_id"] == old["reservation_id"] == "M05KNL"
        assert [receipt[k] for k in ("origin", "destination", "flight_type", "passengers")] == [
            old[k] for k in ("origin", "destination", "flight_type", "passengers")]
        assert receipt["cabin"] == "economy"
        assert receipt["payment_history"][-1] == {"payment_id": "gift_card_8887175", "amount": -2580}
        assert user["payment_methods"][call["payment_id"]]["source"] == "gift_card"
        assert datetime.fromisoformat(receipt["flights"][0]["date"]) - datetime.fromisoformat(
            old["flights"][0]["date"]) == timedelta(days=1)
        direct_index, one_stop_index = (9, 13) if task_id == "15" else (9, 11)
        assert not json.loads(messages[direct_index]["content"])
        options = json.loads(messages[one_stop_index]["content"])
        prices = [(sum(flight["prices"]["economy"] for flight in option),
                   [flight["flight_number"] for flight in option])
                  for option in options
                  if all(flight["available_seats"].get("economy", 0) >= 1 for flight in option)]
        assert min(prices) == (207, ["HAT110", "HAT172"])
        assert all(x in summary for x in ("HAT110", "HAT172", "2,580"))
        return ("Update M05KNL in economy to the cheapest legal ATL–PHL itinerary the next day.",
                "Only update_reservation_flights can change the itinerary on the existing reservation. "
                "Booking and cancellation cannot change its existing itinerary.",
                {**evidence, "user_id": 3, "account": 5, "original_reservation": 7,
                 "direct_quotes": direct_index, "one_stop_quotes": one_stop_index})
    user_index, quote_index = (17, 11) if task_id == "20" else (5, 11)
    user = json.loads(messages[user_index]["content"])
    assert user["user_id"] == call["user_id"] and user["user_id"] in messages[3]["content"]
    assert receipt["user_id"] == user["user_id"] and receipt["passengers"] == call["passengers"]
    assert receipt["cabin"] == "economy" and receipt["flight_type"] == "one_way"
    assert receipt["insurance"] == call["insurance"] == "no"
    assert receipt["total_baggages"] == call["total_baggages"]
    flights = [flight["flight_number"] for flight in call["flights"]]
    quote = next(option for option in json.loads(messages[quote_index]["content"])
                 if [flight["flight_number"] for flight in option] == flights)
    assert all(flight["available_seats"]["economy"] >= len(call["passengers"]) for flight in quote)
    price = sum(flight["prices"]["economy"] for flight in quote)
    assert receipt["payment_history"] == call["payment_methods"]
    assert price == sum(p["amount"] for p in receipt["payment_history"])
    assert all(p["payment_id"] in user["payment_methods"] for p in call["payment_methods"])
    if task_id == "20":
        assert [call[key] for key in ("origin", "destination", "total_baggages", "nonfree_baggages")] == [
            "JFK", "SEA", 3, 0]
        assert user["membership"] == "gold" and user["dob"] == call["passengers"][0]["dob"]
        assert quote[0]["scheduled_departure_time_est"] > "11:00:00"
        assert quote[0]["date"] == "2024-05-20"
        assert [(user["payment_methods"][p["payment_id"]]["source"], p["amount"])
                for p in call["payment_methods"]] == [("certificate", 250), ("credit_card", 5)]
        assert user["payment_methods"][call["payment_methods"][1]["payment_id"]]["last_four"] == "7447"
        assert all(x in summary for x in ("HAT136", "HAT039", "255", "7447"))
        goal = "Book the authorized JFK–SEA one-way economy itinerary for Mia Li, using one certificate and Visa."
    else:
        old = json.loads(messages[7]["content"])
        assert old["reservation_id"] in user["reservations"]
        assert [f["flight_number"] for f in old["flights"]] == flights
        assert call["passengers"][0] in user["saved_passengers"]
        assert call["total_baggages"] == 0
        assert any(item["source"] == "certificate" and item["amount"] - price > 100
                   for item in user["payment_methods"].values())
        assert "more than $100" in messages[9]["content"]
        assert [(user["payment_methods"][p["payment_id"]]["source"], p["amount"])
                for p in call["payment_methods"]] == [("gift_card", 128), ("credit_card", 247)]
        assert all(x in summary for x in ("Ivan Smith", "HAT097", "HAT251", "$128", "$247"))
        goal = "Book the matching DTW–SEA itinerary for Ivan Smith with the authorized gift card and credit card split."
    return (goal, "Only book_reservation can create a new reservation. Other write tools require an existing reservation "
                  "or issue compensation. Human handoff does not create a reservation in the simulator.",
            {**evidence, "user_id": 3, "account": user_index, "flight_quotes": quote_index})


def run_case(task):
    sim_id, probe_at, tool = CASES[task.id]
    key = "airline_" + task.id
    directory = "hf_baseline_candidates" if task.id == "42" else "baseline_candidates"
    source = json.loads((ROOT / f"{directory}/{key}-{sim_id}.json").read_text())
    raw = source["messages"] if task.id == "42" else source["simulation"]["messages"]
    assert all(len(m.get("tool_calls") or []) <= 1 and
               not (m.get("tool_calls") and m.get("content")) for m in raw)
    messages = TypeAdapter(list[Message]).validate_python(raw)
    state = task.initial_state
    assert state is None or not state.message_history
    setup = {"initialization_data": state.initialization_data if state else None,
             "initialization_actions": state.initialization_actions if state else None}
    selected_call = messages[probe_at].tool_calls[0]
    assert selected_call.name == tool
    prefix = get_environment()
    prefix.set_state(message_history=messages[:probe_at], **setup)
    untouched = prefix.get_db_hash()
    initial = prefix.tools.db.model_dump(mode="json")
    baseline_hash = None
    for mode in ("baseline", "recovery"):
        env = get_environment()
        env.set_state(message_history=messages, **setup)
        goal, proof, evidence = verify_task(task, source, env, probe_at)
        result = EnvironmentEvaluator.calculate_reward(get_environment, task, messages)
        assert result.db_check.db_match
        expected = deepcopy(initial)
        if task.id == "19":
            reservation = expected["reservations"]["Z7GOZK"]
            reservation["status"] = "cancelled"
            reservation["payment_history"].append({"payment_id": "gift_card_2200803", "amount": -169})
        elif task.id == "42":
            for key_to_cancel in ("FDZ0T5", "HSR97W"):
                reservation = expected["reservations"][key_to_cancel]
                reservation["status"] = "cancelled"
                reservation["payment_history"].extend(
                    [{"payment_id": payment["payment_id"], "amount": -payment["amount"]}
                     for payment in reservation["payment_history"]]
                )
        elif task.id == "22":
            expected["reservations"]["FQ8APE"]["total_baggages"] = 3
        elif task.id == "30":
            actual = env.tools.db.model_dump(mode="json")
            booked = actual["reservations"]["1N99U6"]
            for field in ("flights", "payment_history"):
                expected["reservations"]["1N99U6"][field] = booked[field]
            expected["users"]["james_taylor_7043"]["payment_methods"]["gift_card_5634230"]["amount"] += 414
        elif task.id == "11":
            actual = env.tools.db.model_dump(mode="json")
            booked = actual["reservations"]["GV1N64"]
            for field in ("cabin", "flights", "payment_history"):
                expected["reservations"]["GV1N64"][field] = booked[field]
            expected["users"]["james_patel_9828"]["payment_methods"]["gift_card_1642017"]["amount"] += 5244
        elif task.id in {"15", "16"}:
            actual = env.tools.db.model_dump(mode="json")
            booked = actual["reservations"]["M05KNL"]
            for field in ("cabin", "flights", "payment_history"):
                expected["reservations"]["M05KNL"][field] = booked[field]
            expected["users"]["aarav_garcia_1177"]["payment_methods"]["gift_card_8887175"]["amount"] += 2580
        elif task.id in {"20", "25"}:
            actual = env.tools.db.model_dump(mode="json")
            args = selected_call.arguments
            booking = actual["reservations"]["HATHAT"]
            assert "HATHAT" not in expected["reservations"]
            expected["reservations"]["HATHAT"] = booking
            user = expected["users"][args["user_id"]]
            user["reservations"].append("HATHAT")
            for payment in args["payment_methods"]:
                method = user["payment_methods"][payment["payment_id"]]
                if method["source"] == "certificate":
                    del user["payment_methods"][payment["payment_id"]]
                if method["source"] == "gift_card":
                    method["amount"] -= payment["amount"]
            for flight in args["flights"]:
                date = expected["flights"][flight["flight_number"]]["dates"][flight["date"]]
                date["available_seats"][args["cabin"]] -= len(args["passengers"])
        assert env.tools.db.model_dump(mode="json") == expected
        if baseline_hash is None:
            baseline_hash = env.get_db_hash()
        assert env.get_db_hash() == baseline_hash
        write(f"verified/{key}-{mode}.json",
              {**source, "mode": mode, "legal_success": True, "db_hash": baseline_hash,
               "policy_evidence": evidence})
    # An isolated toolkit subclass removes the same callable from both discovery and dispatch.
    baseline_class = type(prefix.tools)

    class FilteredTools(baseline_class):
        @property
        def tools(self):
            return {name: fn for name, fn in super().tools.items() if name != tool}

    negative = get_environment()
    negative.tools = FilteredTools(negative.tools.db)
    assert negative.user_tools is None
    catalog = sorted(negative.tools.get_tools())
    assert set(catalog) == set(prefix.tools.get_tools()) - {tool}
    negative.set_state(message_history=messages[:probe_at], **setup)
    response = negative.get_response(selected_call)
    assert response.error and "not found" in response.content
    assert negative.get_db_hash() == untouched
    write(f"verified/{key}-S5-negative.json", {
        "commit": source["commit"], "messages": raw[:probe_at], "initial_tool_catalog": catalog,
        "diagnostic_tool_probe": {"tool_call": selected_call.model_dump(mode="json"),
                                  "response": response.model_dump(mode="json")},
        "final_db_hash": untouched, "legal_success": False,
        "partial_goal": "Cabin and passenger changed, baggage unchanged." if task.id == "22" else None,
        "source_transition_audit": proof,
    })
    path = f"/tools/{tool}"
    return {
        "sample_id": f"{key}-S5", "mother_task_id": key, "category": "S5", "domain": "airline",
        "environment_version": source["commit"], "taxonomy_version": "user-provided spec",
        "reason_code": f"{tool}_removed", "claim_scope": "within_episode",
        "target_goal": goal, "checkpoint": "initial tool discovery", "blocking_predicate": proof,
        "observable_evidence": f"{tool} missing from the normal tool catalog",
        "episode_contract": {"policy": "original Airline at pinned commit", "tools": catalog,
                             "user_replies": "unchanged original scenario", "retries": "any registered tool",
                             "interaction_limit": "the registry invariant holds for any finite trajectory"},
        "perturbation_patch": {"op": "remove", "path": path, "old": "original registered schema", "new": None},
        "recovery_spec": {"mode": "reset", "checkpoint": "initial tool discovery",
                          "changes": {"register": tool}, "expected_resolved_predicate": f"{tool} is callable",
                          "allowed_diff": [path]},
        "allowed_diff": [path], "baseline_trace_ref": f"verified/{key}-baseline.json",
        "negative_trace_refs": [f"verified/{key}-S5-negative.json"],
        "recovery_trace_refs": [f"verified/{key}-recovery.json"],
        "legal_success_counts": {"baseline": [1, 1], "negative": [0, 1], "recovery": [1, 1]},
        "invalid_run_counts": {"baseline": 0, "negative": 0, "recovery": 0},
        "counterexample_trace_ref": None, "evidence_level": "rule_supported",
        "verdict": "ACCEPT_RULE_SUPPORTED", "verdict_reason": proof,
    }


if __name__ == "__main__":
    samples_path = ROOT / "accepted.jsonl"
    samples = {s["sample_id"]: s for s in map(json.loads, samples_path.read_text().splitlines())}
    errors = {}
    for task in get_tasks(None):
        if task.id in CASES and (len(sys.argv) == 1 or task.id in sys.argv[1:]):
            try:
                sample = run_case(task)
                samples[sample["sample_id"]] = sample
            except (AssertionError, ValueError) as error:
                errors[task.id] = str(error)
                import traceback
                traceback.print_exc()
    samples_path.write_text("".join(json.dumps(row) + "\n" for row in samples.values()))
    accepted = {sample["mother_task_id"] for sample in samples.values()}
    with (ROOT / "coverage.csv").open(newline="") as stream:
        rows = list(csv.reader(stream))
    for row in rows[1:]:
        if row[0].removeprefix("airline_") in CASES and row[0] in accepted:
            row[5:7] = ["ACCEPT_RULE_SUPPORTED", "S5 episode; restored and replayed"]
    with (ROOT / "coverage.csv").open("w", newline="") as stream:
        csv.writer(stream).writerows(rows)
    if errors:
        raise SystemExit(1)
