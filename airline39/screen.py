"""Screen replayed traces for sequential tool/response protocol compliance."""
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent

if __name__ == "__main__":
    audit = json.loads((ROOT / "replay_audit.json").read_text())
    coverage = ROOT / "coverage.csv"
    with coverage.open(newline="") as stream:
        rows = list(csv.reader(stream))
    rows[0].extend(["protocol_clean_state_matches", "protocol_violation_state_matches",
                    "review_trace_ref"])
    for row in rows[1:]:
        clean = []
        violation = []
        for run in audit[row[0]]:
            if run["mechanical_status"] != "STATE_MATCH":
                continue
            trace = ROOT / run["trace"]
            data = json.loads(trace.read_text())
            messages = data["simulation"]["messages"]
            issues = [
                index for index, msg in enumerate(messages)
                if len(msg.get("tool_calls") or []) > 1
                or (msg.get("tool_calls") and (msg.get("content") or "").strip())
            ]
            run["tool_message_protocol_violation_indices"] = issues
            (violation if issues else clean).append((len(messages), run["trace"]))
        shortest = min(clean or violation, default=(0, ""))[1]
        row.extend([str(len(clean)), str(len(violation)), shortest])
        if row[5] == "REVIEW" and violation and not clean:
            row[6] = "ALL_REPLAYED_STATE_MATCHES_VIOLATE_TOOL_MESSAGE_PROTOCOL"
    with coverage.open("w", newline="") as stream:
        csv.writer(stream).writerows(rows)
    (ROOT / "replay_audit.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False) + "\n")
