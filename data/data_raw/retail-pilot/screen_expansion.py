"""Inventory the pinned Retail archive and screen prospective legal write traces."""
import hashlib
import json
import re
import sys
from pathlib import Path

from prepare_baselines import ROOT, REVISION, dump, normalized, sha

PREFIXES = ("cancel_", "modify_", "return_", "exchange_")
IDENTITY = {"find_user_id_by_email", "find_user_id_by_name_zip"}


def text(message):
    value = message.get("content") or ""
    try:
        decoded = json.loads(value)
    except (ValueError, TypeError):
        return value
    if isinstance(decoded, dict):
        return " ".join(str(v) for v in decoded.values())
    return value


def screen(messages, expected):
    calls = [(i, c) for i, message in enumerate(messages) for c in message.get("tool_calls") or []]
    writes = [(i, c) for i, c in calls if c["name"].startswith(PREFIXES)]
    if not writes:
        return "NO_WRITE", []
    if not calls or calls[0][1]["name"] not in IDENTITY:
        return "AUTHENTICATION_NOT_FIRST", []
    if sorted(c["name"] for _, c in writes) != sorted(expected):
        return "WRITES_DIFFER_FROM_TASK", []
    evidence = []
    for i, c in writes:
        j = i - 1
        while j > 0 and (messages[j]["role"] == "tool" or messages[j].get("tool_calls")):
            j -= 1
        if messages[j]["role"] != "user" or not re.search(r"\byes\b|\bi confirm\b", text(messages[j]), re.I):
            return "NO_EXPLICIT_YES", []
        if re.search(r"\b(?:if|unless|don't|do not|only if|before you)\b", text(messages[j]), re.I):
            return "CONDITIONAL_CONFIRMATION", []
        k = j - 1
        while k > 0 and (messages[k]["role"] == "tool" or messages[k].get("tool_calls")):
            k -= 1
        if messages[k]["role"] != "assistant" or not re.search(r"confirm|proceed|go ahead", text(messages[k]), re.I):
            return "NO_ACTION_PROPOSAL", []
        evidence.append({"write": i, "confirmation": j, "proposal": k, "call": c})
    return "READY_FOR_POLICY_REVIEW", evidence


def main():
    archive, source, index = map(Path, sys.argv[1:4])
    scope = json.loads((ROOT / "scope.json").read_text())
    committed = json.loads((source / "tau2-bench/data/tau2/domains/retail/tasks.json").read_text())
    tasks = {f"retail_{row['id']}": [a["name"] for a in row["evaluation_criteria"]["actions"] or []
                                   if a["name"].startswith(PREFIXES)] for row in committed}
    audit = {key: [] for key in scope["filtering_task_ids"]}
    inventory = json.loads(index.read_text())
    assert inventory["sha"] == REVISION
    traces = {key: [] for key in audit}

    def add(key, raw, score, location, github=False):
        if key not in audit:
            return
        entry = {"source": location, "score": score}
        audit[key].append(entry)
        if score != 1:
            finish = raw.get("termination_reason") if github else raw.get("meta", {}).get("finish_reason")
            if finish not in {"user_stop", "agent_stop"}:
                entry["screen"] = "ARCHIVED_SCORE_BELOW_ONE_NONTERMINAL"
                return
        if github:
            messages = raw["messages"]
            if any(len(m.get("tool_calls") or []) > 1 or m.get("tool_calls") and (m.get("content") or "").strip()
                   for m in messages):
                entry["screen"] = "TOOL_MESSAGE_PROTOCOL"
                return
        else:
            try:
                messages = normalized(raw["messages"])
            except (IndexError, AssertionError):
                entry["screen"] = "TOOL_MESSAGE_PROTOCOL"
                return
        status, evidence = screen(messages, tasks[key])
        entry["screen"] = status
        if status == "READY_FOR_POLICY_REVIEW":
            traces[key].append({"source": location, "evidence": evidence, "messages": messages, "archive_score": score})

    for item in inventory["siblings"]:
        name = item["rfilename"]
        if not name.endswith(".jsonl"):
            continue
        path = archive / name
        assert path.stat().st_size == item["size"]
        digest = sha(path)
        if item.get("lfs"):
            assert digest == item["lfs"]["sha256"]
        for number, line in enumerate(path.open(), 1):
            row = json.loads(line)
            if row["task_name"] == "retail":
                key = "retail_" + str(row["meta"]["id"]).removeprefix("retail_")
                add(key, row, row["eval_result"]["score"], {"dataset": "hugging_face", "revision": REVISION,
                    "file": name, "line": number, "sha256": digest})
    for path in sorted((source / "pipeline/data/tau2-bench-envs/data/tau2/results_backup/final").glob("*_retail_*.json")):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        for sim in json.loads(path.read_text())["simulations"]:
            add("retail_" + sim["task_id"], sim, sim["reward_info"]["reward"],
                {"dataset": "github", "commit": scope["commit"], "file": str(path.relative_to(source)),
                 "simulation_id": sim["id"], "sha256": digest}, github=True)
    assert all(len(rows) == 46 for rows in audit.values())
    dump("expansion_archive_screen.json", audit)
    output = Path(sys.argv[4])
    output.mkdir(exist_ok=True)
    for key, records in traces.items():
        (output / f"{key}.json").write_text(json.dumps(records, ensure_ascii=False))


if __name__ == "__main__":
    main()
