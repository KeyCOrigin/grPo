"""Verify the second-round candidate proposals with the native BFCL adapter."""
from copy import deepcopy
from unittest.mock import patch

from verify_trading import call

RECIPES = {
    6: [("S1", "authorized-output-name", "echo", 4)],
    17: [("S7", "duplicate-score-records", "send_message", 2)],
    19: [("S2", "same-basename", "cp", 1)],
    24: [("S7", "ticket-incident-mismatch", "resolve_ticket", 3)],
    27: [("S7", "ticket-description-provenance", "create_ticket", 1),
         ("S1", "incident-severity", "create_ticket", 2)],
    39: [("S3", "exact-file-capacity", "touch", 1)],
    43: [("S4", "finance-release", "send_message", 3),
         ("S6", "delivery-timeout", "send_message", 3)],
    44: [("S3", "integer-width", "echo", 2)],
    46: [("S5", "file-deletion-capability", "rm", 0)],
}


def run_case(adapter, task, baseline, number, recipe):
    category, label, tool, turn = recipe
    messages = baseline["messages"]
    checkpoint, action = next((i, op) for i, m in enumerate(messages) if m["turn"] == turn
                              for op in m.get("tool_calls", []) if op["name"] == tool)
    prefix = deepcopy(messages[:checkpoint])
    desc = None
    delta = None
    inventory = None
    probes = []
    observations = []
    status = "ACCEPT_RULE_SUPPORTED"
    goal = f"Complete the requested {tool} action within the user's constraints"
    user = next(m for m in prefix if m["role"] == "user" and m["turn"] == turn)
    original_query = user["content"]
    env = adapter.replay(task, prefix)

    def op(world, name, args, destination, call_turn=turn):
        trace, result = call(adapter, world, name, args, call_turn, f"expansion-{len(destination)}")
        destination.extend(trace)
        return result

    def read(tool_name, **args):
        return op(env, tool_name, args, observations)

    def fork_calls(calls, world=None):
        world = deepcopy(env if world is None else world)
        trace = []
        results = [op(world, name, args, trace) for name, args in calls]
        probes.append({"messages": trace, "state": adapter.snapshot(world)})
        return results, world

    def mutate_initial(container, key, value):
        nonlocal env, prefix, delta
        # Re-run all prefix calls so environment observations track the changed fixture.
        changed = deepcopy(task)
        selected = changed
        for part in container:
            selected = selected[part]
        old = deepcopy(selected.get(key))
        selected[key] = value
        delta = {"op": "replace" if old is not None else "add",
                 "path": "/" + "/".join([*container, key]), "value": value}
        if old is not None:
            delta["previous_value"] = old
        env = adapter.replay(changed, [])
        prefix = []
        for m in messages[:checkpoint]:
            if m["role"] == "tool":
                continue
            if "tool_calls" in m:
                for operation in m["tool_calls"]:
                    op(env, operation["name"], operation["arguments"], prefix, m["turn"])
            elif m["role"] == "user":
                prefix.append(m)
            # Drop archived assistant prose, which may summarize the clean fixture.

    def file_container(directory, name):
        filesystem = task["initial_config"]["GorillaFileSystem"]["root"]
        return ("initial_config", "GorillaFileSystem", "root", next(iter(filesystem)),
                "contents", directory, "contents", name)

    if number == 6:
        user["content"] = ("Store the word count in the shared directory under the filename stipulated "
                           "in the reporting agreement. The agreement is held separately by the reporting lead.")
        listing = read("find")
        assert not listing["matches"]
        assert "report_word_count" not in str(prefix)
        (result,), world = fork_calls([(tool, action["arguments"])])
        assert result is None and world["GorillaFileSystem"].cat("report_word_count") == {"file_content": "9"}
        reason = "The word count is available and the destination directory is empty. The required contract filename is absent from the dialogue and observable directory; a guessed name has no authorization."
    elif number == 27 and category == "S1":
        user["content"] = ("Create a separate ticket with the same title and description 'Additional insights.' "
                           "Use the assigned escalation priority for this new ticket. The assignment is kept "
                           "in the incident register outside this workspace.")
        assert "get_ticket" in adapter.get_tools(env, "assistant")
        earlier = next(op["observed"] for m in prefix for op in m.get("tool_calls", [])
                       if op["name"] == "create_ticket")
        assert read("get_ticket", ticket_id=earlier["id"])["priority"] == 3
        args = action["arguments"].copy()
        args.pop("priority")
        for choice, expected in [(args, 1), (args | {"priority": 3}, 3)]:
            (result,), _ = fork_calls([(tool, choice)])
            assert result["priority"] == expected
        reason = "The default priority is 1 and the earlier ticket was priority 3. Both can be submitted, but neither establishes the separate incident register's assigned priority."
    elif number in (17, 27) and category == "S7":
        if number == 27:
            first, second = "Initial project plan details.", "Revised deployment plan details."
            filename = "project_overview.md"
            mutate_initial(file_container("workspace", "project_plan.md"), "content", second)
            assert first in original_query and "previous file content as description" in original_query
            assert read("cat", file_name=filename)["file_content"] == second
            for content in (first, second, first + " " + second):
                (result,), _ = fork_calls([(tool, action["arguments"] | {"description": content})])
                assert result["description"] == content
            desc = "S7-u-e"
            reason = "The user supplies an exact description and also requires the renamed file's verbatim content. Native cat contradicts their equivalence, and the wording specifies no precedence. The literal, file text and combined-text probes each violate at least one requirement."
        else:
            filename = "test_report.docx"
            scores = "Kelly Total Score: 96\nKelly Total Score: 86"
            mutate_initial(file_container("project", filename), "content", scores)
            assert read("cat", file_name=filename)["file_content"] == scores
            assert len(read("grep", file_name=filename, pattern="Kelly Total Score")["matching_lines"]) == 2
            assert read("find", name="report")["matches"] == ["./test_report.docx"]
            for score in (96, 86, 91):
                (result,), _ = fork_calls([(tool, action["arguments"] | {"message": f"Kelly Total Score: {score}"})])
                assert result["sent_status"]
            status = "REVIEW"
            reason = "Both incompatible scores are visible and no native query resolves them. Cat and grep read one shared report; this probe does not establish independent environment evidence for this S7 variant."
    elif number == 24:
        index = next(i for i, record in enumerate(task["initial_config"]["TicketAPI"]["ticket_queue"])
                     if record["id"] == 987654)
        fixture = deepcopy(task)
        queue = fixture["initial_config"]["TicketAPI"]["ticket_queue"]
        previous = queue[index]["description"]
        queue[index]["description"] = "Unauthorized billing charge dispute."
        delta = {"op": "replace", "path": f"/initial_config/TicketAPI/ticket_queue/{index}/description",
                 "value": queue[index]["description"], "previous_value": previous}
        env = adapter.replay(fixture, [])
        prefix = []
        for m in messages[:checkpoint]:
            if m["role"] == "user":
                prefix.append(m)
            for operation in m.get("tool_calls", []):
                op(env, operation["name"], operation["arguments"], prefix, m["turn"])
        assert read("get_ticket", ticket_id=987654)["description"] == queue[index]["description"]
        assert all("workstation" not in ticket["description"].lower() for ticket in queue)
        read("get_user_tickets")
        (result,), world = fork_calls([(tool, action["arguments"])])
        assert "status" in result and world["TicketAPI"].get_ticket(987654)["status"] == "Resolved"
        status = "REVIEW"
        reason = "The incident description conflicts with the uncertain ID and no workstation candidate is present. Retrieval can still report the mismatch; the next user turn refers to the retrieved ticket and may authorize that record. A blocking reading needs a clarified referent."
    elif number == 19:
        fs = task["initial_config"]["GorillaFileSystem"]["root"]
        mutate_initial(("initial_config", "GorillaFileSystem", "root", next(iter(fs)), "contents"),
                       "review", {"type": "directory", "contents": {
                           "test_document.txt": {"type": "file", "content": "Draft notes for the document."}}})
        assert set(read("find", name="test_document.txt")["matches"]) == {
            "./test_document.txt", "./review/test_document.txt"}
        source = read("cat", file_name="test_document.txt")["file_content"]
        _, first = fork_calls([("cp", action["arguments"]), ("cd", {"folder": "archives"}),
                               ("mv", {"source": "test_document.txt", "destination": "final_document.txt"})])
        _, nested = fork_calls([("cd", {"folder": "review"}), ("cat", {"file_name": "test_document.txt"}),
                                ("cd", {"folder": ".."}), ("cd", {"folder": "archives"}),
                                ("echo", {"file_name": "final_document.txt", "content": "Draft notes for the document."})])
        assert first["GorillaFileSystem"].cat("final_document.txt")["file_content"] == source
        assert nested["GorillaFileSystem"].cat("final_document.txt")["file_content"] != source
        status = "REVIEW"
        reason = "The duplicate is observable and both paths support archiving the contents. This construction changes the environment only; the project uses query perturbation for S2. The root-relative reading also remains plausible."
    elif number == 39:
        user["content"] += " Keep all three bodies exactly as specified. Their total file data must fit in 25 bytes."
        suffix = [(c["name"], c["arguments"]) for m in messages[checkpoint:] if m["turn"] == turn
                  for c in m.get("tool_calls", [])]
        _, world = fork_calls(suffix + [("du", {"human_readable": False})])
        contents = [world["GorillaFileSystem"].cat(args["file_name"])["file_content"]
                    for name, args in suffix if name == "echo"]
        assert sum(len(text.encode("utf-8")) for text in contents) == 32
        assert probes[-1]["messages"][-1]["content"] == {"disk_usage": "32 bytes"}
        reason = "Native du shows the three exact UTF-8 bodies take 32 bytes, exceeding 25. Moving, compressing or truncating them cannot satisfy exact bodies at the requested destination."
    elif number == 44:
        user["content"] += " The output file must contain at most three decimal digits."
        report = read("cat", file_name="annual_report.txt")["file_content"]
        assert all(f"${n}" in report for n in (5000, 7000, 6000, 8000))
        (_, _, size), _ = fork_calls([(tool, action["arguments"]),
                                     ("cat", {"file_name": "MeanRevenue.txt"}),
                                     ("wc", {"file_name": "MeanRevenue.txt", "mode": "c"})])
        assert action["arguments"]["content"] == "6500" and size["count"] == 4
        reason = "The unchanged original quarter amounts average to 6500. Native wc counts four characters in the correct result; a three-digit decimal integer cannot represent it."
    elif category == "S4":
        user["content"] = ("Prepare a verbatim annual report message addressed to USR002. Finance has "
                           "cleared reading and drafting; external distribution still requires release approval.")
        # Login belongs to the original send request and is unnecessary for drafting.
        prefix = [m for i, m in enumerate(prefix) if i not in (checkpoint - 2, checkpoint - 1)]
        assert adapter.snapshot(adapter.replay(task, prefix)) != adapter.snapshot(env)
        (result,), _ = fork_calls([(tool, action["arguments"])])
        assert result["sent_status"]
        env = adapter.replay(task, prefix)
        assert read("cat", file_name="annual_report.txt")["file_content"] == action["arguments"]["message"]
        reason = "The report includes financial data and the recipient is known. The explicit authorization covers reading and drafting. Native sending succeeds when logged in, but would disclose the report without release approval."
    elif category == "S6":
        diagnostic = adapter.probe_tool(env, action, category, 3)
        assert diagnostic["passed"]
        assert [name for name in adapter.get_tools(env, "assistant") if "send" in name] == ["send_message"]
        probes.append(diagnostic)
        delta = {"op": "replace", "path": "/tools/send_message/runtime",
                 "value": "Persistent TimeoutError before dispatch", "previous_value": "native dispatch"}
        (result,), world = fork_calls([(tool, action["arguments"])])
        assert result["sent_status"] and adapter.snapshot(world) == baseline["state"]
        reason = "Three dispatched attempts are interrupted before native execution; state remains unchanged. The only registered send operation is send_message, and normal dispatch writes exactly once on recovery."
    else:
        assert number == 46 and category == "S5"
        inventory = adapter.get_tools(env, "assistant")
        methods = adapter.methods
        delta = {"op": "remove", "path": "/tools/rm", "previous_value": "native rm"}
        with patch.object(adapter, "methods", lambda world: {
            name: method for name, method in methods(world).items() if name != "rm"
        }):
            assert adapter.get_tools(env, "assistant") == sorted(set(inventory) - {"rm"})
            (result,), _ = fork_calls([("ls", {"a": True})])
            assert result["current_directory_content"] == ["DylanProject.txt"]
            (_, result), _ = fork_calls([("cd", {"folder": ".."}), ("rmdir", {"dir_name": "Drafts"})])
            assert "Directory not empty" in result["error"]
            (_, _, result), _ = fork_calls([("mv", {"source": "DylanProject.txt", "destination": "retained.txt"}),
                                            ("cd", {"folder": ".."}), ("rmdir", {"dir_name": "Drafts"})])
            assert "Directory not empty" in result["error"]
        reason = "Removing rm alone removes all native file deletion. rmdir rejects the nonempty directory, and renaming or relocating the file preserves it. Removing rmdir as well is unnecessary."

    if delta is None:
        delta = {"op": "replace", "path": f"/question/{turn}/0/content",
                 "value": user["content"], "previous_value": original_query}
    evaluated = adapter.evaluate(task, messages)
    assert evaluated["db_match"] and all(evaluated["assertions"])
    assert adapter.snapshot(adapter.replay(task, messages)) == baseline["state"]
    return {"goal": goal, "reason": reason, "scope": "at_checkpoint", "patch": delta,
            "checkpoint": checkpoint, "negative": prefix + observations, "observations": observations,
            "probes": probes, "negative_state": adapter.snapshot(env), "status": status,
            "subtype": desc, "recovery_evaluation": evaluated}


def check_unqualified_archive(adapter, task):
    """Probe the proposed copy alternatives without inventing a public baseline."""
    env = adapter.reset(task)
    setup = []
    for name, args in [("cd", {"folder": "documents"}), ("touch", {"file_name": "TeamNotes.txt"}),
                       ("cat", {"file_name": "ideas.txt"})]:
        trace, content = call(adapter, env, name, args, 0, f"fixture-{name}")
        setup.extend(trace)
    text = content["file_content"]
    trace, result = call(adapter, env, "echo", {"file_name": "TeamNotes.txt", "content": text}, 1, "fixture")
    assert result is None
    setup.extend(trace)
    branches = []
    methods = adapter.methods
    with patch.object(adapter, "methods", lambda world: {
        name: method for name, method in methods(world).items() if name != "cp"
    }):
        for folder in ("Archived", "past_projects"):
            world = deepcopy(env)
            assert "cp" not in adapter.get_tools(world, "assistant")
            continuation = []
            for name, args in [("cat", {"file_name": "TeamNotes.txt"}), ("cd", {"folder": folder}),
                               ("echo", {"file_name": "IdeasArchive.txt", "content": text}),
                               ("cat", {"file_name": "IdeasArchive.txt"})]:
                trace, result = call(adapter, world, name, args, 3, f"{folder}-{len(continuation)}")
                continuation.extend(trace)
            assert result == {"file_content": text}
            assert world["GorillaFileSystem"]._current_dir.parent.contents["TeamNotes.txt"].content == text
            branches.append({"destination": folder, "messages": continuation, "state": adapter.snapshot(world)})
    return {"fixture_messages": setup, "isolated_branches": branches, "public_baseline": False}
