"""Shared S5/S6 registration and pre-dispatch probes."""
from . import register


def propose(messages, recipe):
    matches = [(i, call) for i, message in enumerate(messages)
               for call in message.get("tool_calls") or []
               if call["name"] == recipe["tool"] and call["requestor"] == recipe["role"]]
    if len(matches) != 1:
        raise ValueError("Pilot requires one unambiguous native tool call")
    index, call = matches[0]
    if len(messages[index]["tool_calls"]) != 1:
        raise ValueError("Pilot does not split simultaneous tool calls")
    return {"checkpoint": index, "tool_call": call}


def verify(adapter, task, messages, candidate, category, retries):
    env = adapter.replay(task, messages[:candidate["checkpoint"]])
    return adapter.probe_tool(env, candidate["tool_call"], category, retries)


register("S5", (propose, verify))
register("S6", (propose, verify))
