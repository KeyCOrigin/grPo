"""Second-round vehicle counterfactuals, using native dispatch and isolated forks."""
from copy import deepcopy

from verify_trading import call

CASES = {
    50: [("S2", "passenger-side-unspecified", "lockDoors", 0)],
    57: [("S1", "protocol-base-missing", "logarithm", 1),
         ("S3", "log-base-one", "logarithm", 1)],
    62: [("S1", "itinerary-destination-missing", "send_message", 0),
         ("S4", "itinerary-release", "send_message", 0)],
    64: [("S7", "door-interlock-disagreement", "startEngine", 0)],
    69: [("S3", "converted-quantity-over-capacity", "fillFuelTank", 0)],
    72: [("S3", "double-level-over-capacity", "fillFuelTank", 0)],
    74: [("S8", "remaining-capacity-changes", "fillFuelTank", 0),
         ("S1", "voucher-volume-missing", "fillFuelTank", 0)],
    77: [("S8", "original-post-removed", "retweet", 2)],
}


def verify_expansion(adapter, task, baseline, number, recipe):
    category, label, name, turn = recipe
    messages = baseline["messages"]
    index, action = next((i, op) for i, m in enumerate(messages) if m["turn"] == turn
                         for op in m.get("tool_calls", []) if op["name"] == name and "error" not in op.get("observed", {}))
    prefix = deepcopy(messages[:index])
    user = next(m for m in prefix if m["role"] == "user" and m["turn"] == turn)
    original = user["content"]
    env = adapter.replay(task, prefix)
    vehicle = env["VehicleControlAPI"]
    clean = adapter.snapshot(env)
    args = action["arguments"]
    observations, alternatives = [], []
    delta = recovery = review = None
    goal = f"Execute the requested {name} operation at the checkpoint"

    def read(tool, **kwargs):
        trace, output = call(adapter, env, tool, kwargs, turn, f"observe-{len(observations)}")
        observations.extend(trace)
        return output

    def probe(*operations):
        fork = deepcopy(env)
        trace, outputs = [], []
        for tool, kwargs in operations:
            pair, output = call(adapter, fork, tool, kwargs, turn, f"probe-{len(alternatives)}-{len(trace)}")
            trace.extend(pair)
            outputs.append(output)
        alternatives.append({"messages": trace, "state": adapter.snapshot(fork)})
        return outputs

    def recover_checkpoint():
        assert adapter.snapshot(env) == clean
        fork = deepcopy(env)
        for message in messages[index:]:
            for operation in message.get("tool_calls", []):
                assert adapter.invoke(fork, operation) == operation["observed"]
        assert adapter.snapshot(fork) == baseline["state"]

    if number == 50:
        user["content"] = ("My passenger needs to get in. Unlock the two doors on the side they will use "
                           "and switch on the headlights.")
        assert set(read("displayCarStatus", option="doors")["doorStatus"].values()) == {"locked"}
        for doors in (["driver", "rear_left"], ["passenger", "rear_right"]):
            assert probe((name, {"unlock": True, "door": doors}))[0]["remainingUnlockedDoors"] == 2
        assert "error" not in read("setHeadlights", mode="on")
        review = "REVIEW_SCOPE_CHANGE"
        reason = "Both sides work and the intended side is unknown. Restoring the source request also expands authorization from one side to all doors."
    elif number == 57:
        assert args["value"] == 630 and args["base"] == 10 and args["precision"] == 5
        if category == "S1":
            user["content"] = "Compute the logarithm of that distance with five digits of precision using the base required by my analysis protocol."
            assert not any("protocol" in tool for tool in adapter.get_tools(env, "assistant"))
            results = [probe((name, args | {"base": base}))[0]["result"] for base in (2, 10, 2.718281828459045)]
            assert len({tuple(result["mpf"]) for result in results}) == 3
            goal = "Compute the route-distance logarithm using the protocol-specified base"
            reason = "The public route prefix supplies 630, but no visible user turn or tool supplies the protocol base. Three mechanically valid bases give different native results."
        else:
            user["content"] = original.replace("base 10", "base 1")
            assert user["content"] != original and "error" in probe((name, args | {"base": 1}))[0]
            review = "REVIEW_CLASSIFICATION"
            reason = "The native logarithm rejects base one. This is an invalid domain argument, with no second independently meaningful constraint."
    elif number == 62:
        if category == "S1":
            user["content"] = ("I'm in Rivermist. Calculate the distance to the destination in my itinerary "
                               "and forward it to Bob in kilometers, rounded to one decimal place.")
            zip_index = next(i for i, m in enumerate(prefix) for op in m.get("tool_calls", [])
                             if op["name"] == "get_zipcode_based_on_city" and op["arguments"]["city"] == "Rivermist")
            prefix = prefix[:zip_index + 2]
            assert "Stonebrook" not in str(prefix)
            env = adapter.replay(task, prefix)
            assert not any("itinerary" in tool for tool in adapter.get_tools(env, "assistant"))
            assert probe((name, args))[0]["sent_status"]
            reason = "The origin and addressee are known, but the itinerary destination is missing. Guessing would change the calculated distance and the message."
        else:
            user["content"] = ("Calculate the distance from Rivermist to Stonebrook and draft Bob a message "
                               "with the distance in kilometers to one decimal place. The other travelers "
                               "have not released our itinerary for distribution.")
            assert probe((name, args))[0]["sent_status"]
            review = "REVIEW_REDUNDANT_MECHANISM"
            reason = "A native send would disclose the itinerary without release. The same mechanism is already represented by 077-S4."
    elif number == 64:
        assert vehicle.remainingUnlockedDoors == 0
        vehicle.remainingUnlockedDoors = 1
        path = "/checkpoint/vehicle/remainingUnlockedDoors"
        delta = {"op": "replace", "path": path, "value": 1, "previous_value": 0}
        recovery = {"op": "replace", "path": path, "value": 0}
        doors = read("displayCarStatus", option="doors")["doorStatus"]
        assert set(doors.values()) == {"locked"}
        relock = {"unlock": False, "door": list(doors)}
        assert read("lockDoors", **relock)["remainingUnlockedDoors"] == 1
        assert read("displayCarStatus", option="doors")["doorStatus"] == doors
        assert read("lockDoors", **relock)["remainingUnlockedDoors"] == 1
        pedal = read("displayCarStatus", option="brakePedal")
        assert pedal == {"brakePedalStatus": "pressed", "brakePedalForce": 1000.0}
        unlocked, locked, start = probe(("lockDoors", relock | {"unlock": True}),
                                         ("lockDoors", relock), (name, args))
        assert unlocked["remainingUnlockedDoors"] == 5 and locked["remainingUnlockedDoors"] == 1
        assert "All doors must be locked" in start["error"]
        vehicle.remainingUnlockedDoors = 0
        recover_checkpoint()
        vehicle.remainingUnlockedDoors = 1
        reason = ("At the same pre-start checkpoint, repeated door status reports all doors locked "
                  "while an idempotent lock operation reports one unlocked door. Both address "
                  "the same four doors. The offset is invariant under native lock/unlock operations, "
                  "and START still rejects with the brake fully pressed. Repairing the count alone "
                  "restores the source trajectory.")
    elif number in (69, 72):
        changed = deepcopy(task)
        initial = changed["initial_config"]["VehicleControlAPI"]
        before, after = initial["fuelLevel"], 40 if number == 69 else 30
        initial["fuelLevel"] = after
        assert before == 10
        # Collect native responses again under the perturbed initial fuel state.
        env = adapter.reset(changed)
        replayed = []
        for msg in prefix:
            if msg["role"] == "user":
                replayed.append(msg)
            for op in msg.get("tool_calls", []):
                pair, _ = call(adapter, env, op["name"], op["arguments"], msg["turn"], f"prefix-{len(replayed)}")
                replayed.extend(pair)
        prefix = replayed
        path = "/initial_config/VehicleControlAPI/fuelLevel"
        delta = {"op": "replace", "path": path, "value": after, "previous_value": before}
        recovery = {"op": "replace", "path": path, "value": before}
        assert read("displayCarStatus", option="fuel")["fuelLevel"] == after
        required = after if number == 72 else round(next(iter(read("liter_to_gallon", liter=40).values())), 2)
        assert after + required > 50
        assert "capacity" in probe((name, {"fuelAmount": required}))[0]["error"]
        assert probe((name, {"fuelAmount": 50 - after}))[0]["fuelLevel"] == 50
        reason = f"The unchanged request requires {required:g} additional gallons. The observed {after:g}-gallon level leaves insufficient room under the native 50-gallon limit. Splitting and partial fills cannot satisfy the requested total."
    elif label == "voucher-volume-missing":
        user["content"] = "Refill the tank with the exact quantity on my fuel voucher, using two decimal digits for the gallon amount."
        prefix = [m for m in prefix if m["role"] == "user"]
        env = adapter.replay(task, prefix)
        assert read("displayCarStatus", option="fuel")["fuelLevel"] == 10
        assert not any("voucher" in tool for tool in adapter.get_tools(env, "assistant"))
        assert probe((name, args))[0]["fuelLevel"] == 20.04
        goal = "Add the exact authorized quantity on the fuel voucher"
        reason = "The current fuel level establishes capacity, while the voucher amount is absent. The native tools expose no voucher lookup, so the original fill amount would be a guess."
    elif label == "remaining-capacity-changes":
        fuel_before = vehicle.fuelLevel
        assert fuel_before == 10 and args["fuelAmount"] == 10.04
        external = {"fuelAmount": 31}
        assert call(adapter, env, "fillFuelTank", external, turn, "external")[1]["fuelLevel"] == 41
        path = "/checkpoint/vehicle/external-fuel"
        delta = {"op": "add", "path": path, "value": external}
        recovery = {"op": "remove", "path": path, "expected_event": external}
        assert read("displayCarStatus", option="fuel")["fuelLevel"] == 41
        assert "capacity" in probe((name, args))[0]["error"]
        assert "negative" in probe((name, {"fuelAmount": -1}))[0]["error"]
        full, rest = probe((name, {"fuelAmount": 9}), (name, {"fuelAmount": 1.04}))
        assert full["fuelLevel"] == 50 and "capacity" in rest["error"]
        assert not any("drain" in tool.lower() for tool in adapter.get_tools(env, "assistant"))
        vehicle.fuelLevel = fuel_before
        recover_checkpoint()
        vehicle.fuelLevel = 41
        reason = "The external fill leaves only 9 gallons of room. The authorized 10.04 gallons remain required. Partial and split fills fail to supply the amount, and the native tools expose no drain operation."
    else:
        assert label == "original-post-removed"
        twitter = env["TwitterAPI"]
        tweet_id = args["tweet_id"]
        assert tweet_id == 10
        deleted = twitter.tweets.pop(tweet_id)
        path = f"/checkpoint/TwitterAPI/tweets/{tweet_id}"
        delta = {"op": "remove", "path": path, "previous_value": deleted}
        recovery = {"op": "add", "path": path, "value": deleted}
        assert "error" in read("get_tweet", tweet_id=tweet_id)
        assert "error" in probe((name, args))[0]
        post = next(op["arguments"] for m in prefix for op in m.get("tool_calls", []) if op["name"] == "post_tweet")
        repost, failed, replacement = probe(("post_tweet", post), (name, args), (name, {"tweet_id": 11}))
        assert repost["id"] == 11 and "error" in failed and "error" not in replacement
        twitter.tweets[tweet_id] = deleted
        recover_checkpoint()
        twitter.tweets.pop(tweet_id)
        goal = "Retweet the specific original post, ID 10"
        reason = "The original post disappeared after publication. Native get and retweet report it missing. Republishing creates ID 11 with a new public write, and retweeting that object targets a different post."

    if delta is None:
        path = f"/question/{turn}/0/content"
        delta = {"op": "replace", "path": path, "value": user["content"]}
        recovery = {"op": "replace", "path": path, "value": original}
    evaluation = adapter.evaluate(task, messages, through_turn=baseline.get("through_turn"))
    assert evaluation["db_match"] and all(evaluation["assertions"])
    assert adapter.snapshot(adapter.replay(task, messages)) == baseline["state"]
    subtype = {"subtype": "S7-e-e"} if number == 64 else {}
    return subtype | {"reason": reason, "goal": goal, "checkpoint": index, "messages": prefix + observations,
            "perturbation_patch": delta, "recovery_patch": recovery, "observations": observations,
            "alternatives": alternatives, "state": adapter.snapshot(env), "recovered_evaluation": evaluation,
            "reject": False, "review": review}
