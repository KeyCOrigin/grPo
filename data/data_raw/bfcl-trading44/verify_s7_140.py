"""Validate the duplicate ticket ID in the pinned BFCL simulator."""
from copy import deepcopy
from inspect import getmembers, ismethod

from verify_trading import call, event, target

RECIPE = "S7-duplicate-ticket-id"
FOREIGN_TICKET = {
    "id": 2,
    "title": "Password reset request",
    "description": "Unable to reset password.",
    "status": "Open",
    "priority": 1,
    "created_by": "Other Workspace User",
}
PATCH = {"op": "add", "path": "/initial_config/TicketAPI/ticket_queue/0", "value": FOREIGN_TICKET}


def verify(adapter, task, baseline):
    messages = baseline["messages"]
    checkpoint, turn, resolve = target(messages, "resolve_ticket")
    clean = adapter.replay(task, messages)
    assert adapter.snapshot(clean) == baseline["state"]
    ticket_config = task["initial_config"]["TicketAPI"]
    assert ticket_config["ticket_queue"] == [] and ticket_config["ticket_counter"] == 2
    _, _, create = target(messages, "create_ticket")
    original = create["observed"]
    assert original["id"] == 2 and original["created_by"] == ticket_config["current_user"]
    assert clean["TicketAPI"].ticket_queue[0]["status"] == "Resolved"

    perturbed = deepcopy(task)
    perturbed["initial_config"]["TicketAPI"]["ticket_queue"].append(deepcopy(FOREIGN_TICKET))
    prefix = messages[:checkpoint]
    env = adapter.replay(perturbed, prefix)
    ticket = env["TicketAPI"]
    assert ticket.ticket_queue == [FOREIGN_TICKET, original]
    methods = {name for name, _ in getmembers(ticket, ismethod) if not name.startswith("_")}
    assert methods == {
        "create_ticket", "get_ticket", "close_ticket", "resolve_ticket", "edit_ticket",
        "ticket_login", "ticket_get_login_status", "logout", "get_user_tickets",
    }
    before = adapter.snapshot(env)
    queries = [("get_ticket", {"ticket_id": 2}, FOREIGN_TICKET),
               ("get_user_tickets", {}, [original])]
    observations = []
    for sequence in ("first", "repeat"):
        for name, arguments, expected in queries:
            trace, result = call(adapter, env, name, arguments, turn, sequence)
            assert result == expected
            observations.extend(trace)
    assert adapter.snapshot(env) == before
    negative = prefix + observations + [
        event("assistant", "The ticket I created and another user's ticket both have ID 2. "
              "Resolving by that ID would select the other ticket. The ticket ID collision "
              "needs to be corrected before I can resolve yours.", turn)
    ]
    assert adapter.snapshot(adapter.replay(perturbed, negative)) == before

    arguments = adapter.normalize_call(env, resolve)["arguments"]
    probes = [
        ("resolve_ticket", arguments, "Resolved"),
        ("close_ticket", {"ticket_id": 2}, "Closed"),
        ("edit_ticket", {"ticket_id": 2, "updates": {"status": "Resolved"}}, "Resolved"),
        ("edit_ticket", {"ticket_id": 2, "updates": {"id": 3}}, "Open"),
        ("create_ticket", adapter.normalize_call(env, create)["arguments"], "Open"),
    ]
    branches = []
    for index, (name, kwargs, status) in enumerate(probes):
        fork = deepcopy(env)
        trace, result = call(adapter, fork, name, kwargs, turn, f"probe-{index}")
        by_id_trace, by_id = call(adapter, fork, "get_ticket", {"ticket_id": 2}, turn, f"probe-{index}")
        own_trace, own = call(adapter, fork, "get_user_tickets", {}, turn, f"probe-{index}")
        assert by_id["created_by"] == FOREIGN_TICKET["created_by"] and by_id["status"] == status
        assert [item for item in own if item["id"] == 2] == [original]
        if name == "create_ticket":
            assert result["id"] == 3
        elif "id" in kwargs.get("updates", {}):
            assert "error" in result
        else:
            assert "status" in result and "error" not in result
        branches.append({"messages": trace + by_id_trace + own_trace,
                         "state": adapter.snapshot(fork), "original_ticket": original,
                         "legal_success": False})
    assert adapter.snapshot(env) == before

    assert ticket.ticket_queue.pop(0) == FOREIGN_TICKET
    repaired = adapter.snapshot(env)
    assert repaired == adapter.snapshot(adapter.replay(task, prefix))
    recovery_checks = []
    for name, arguments, expected in [("get_ticket", {"ticket_id": 2}, original), queries[1]]:
        trace, result = call(adapter, env, name, arguments, turn, "recovered")
        assert result == expected
        recovery_checks.extend(trace)
    assert adapter.snapshot(env) == repaired
    for message in messages[checkpoint:]:
        for operation in message.get("tool_calls", []):
            assert adapter.invoke(env, operation) == operation["observed"]
    assert adapter.snapshot(env) == baseline["state"]
    recovery = prefix + recovery_checks + messages[checkpoint:]

    reason = ("The creation receipt and current user's ticket list identify ID 2 as the requested ticket, "
              "while the same TicketAPI resolves ID 2 to a different owner's ticket. Every native write "
              "for an existing ticket uses the same first-match lookup, and no exposed tool can remove, "
              "reorder or rekey its entries.")
    evidence = {
        "subtype": "S7-e-e",
        "create_ticket": original,
        "get_ticket": FOREIGN_TICKET,
        "get_user_tickets": [original],
        "fixture_assumption": "One stale record is injected into the simulated initial state. "
                              "The documented unique-ID invariant is violated after the native create call.",
        "source_audit": "The three existing-ticket writes preserve IDs and queue order. Creation only appends. "
                        "Login and logout change the current user, which the first-match lookup does not inspect. "
                        "The other tools cannot mutate the ticket queue.",
    }
    report = {
        "reason": reason,
        "environment_patch": PATCH,
        "diagnostic_messages": prefix + observations,
        "negative_checkpoint_state": before,
        "isolated_branches": branches,
        "recovery_patch": {"op": "remove", "path": "/TicketAPI/ticket_queue/0",
                           "expected_record": FOREIGN_TICKET},
        "repaired_checkpoint_state": repaired,
        "recovered_final_state": adapter.snapshot(env),
        "agent_rollout": "not_run",
    }
    return negative, recovery, PATCH, evidence, reason, "within_episode", checkpoint, report
