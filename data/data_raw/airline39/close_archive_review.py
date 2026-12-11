"""Attach the complete public-archive search to unresolved Airline tasks."""
import csv
import json
from collections import Counter

from verify_40 import ROOT, write


def main():
    source = json.loads((ROOT / "complete_review_replays.json").read_text())
    coverage_path = ROOT / "coverage.csv"
    with coverage_path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    findings_path = ROOT / "remaining_review.json"
    findings = json.loads(findings_path.read_text())
    summary = {}
    for row in rows:
        key = row["mother_task_id"]
        if key not in source["tasks"]:
            continue
        records = source["tasks"][key]
        counts = Counter(record["result"] for record in records)
        matched = [record for record in records if record["result"] == "STATE_MATCH"]
        clean = [record for record in matched if not record["protocol_violation_indices"]]
        clean_new = [record for record in clean if record["archive_score"] != 1]
        evidence = {
            "archive_attempts": len(records),
            "replay_results": dict(counts),
            "protocol_clean_state_matches": len(clean),
            "below_full_score_clean_state_matches": len(clean_new),
            "below_full_score_clean_trace_refs": [record["trace"] for record in clean_new],
        }
        summary[key] = evidence
        if row["verdict"] == "REVIEW":
            assert key in findings
            if clean_new:
                assert key == "airline_5" and len(clean_new) == 1
                record = clean_new[0]
                candidate = json.loads((ROOT / record["trace"]).read_text())
                turns = candidate["messages"]
                assert not record["tool_calls"] and all(
                    "mei_brown_7075" not in (message.get("content") or "")
                    for message in turns if message["role"] == "user"
                )
                evidence["new_candidate_review"] = {
                    "trace": record["trace"], "accepted_as_baseline": False,
                    "reason": "The user never supplies the account ID; the trace never verifies account tier "
                              "and only reproduces a clarification loop.",
                }
            if key == "airline_38":
                writes = {"cancel_reservation", "update_reservation_flights"}
                without_prerequisite = [record for record in matched
                                        if "send_certificate" in record["tool_calls"]
                                        and not writes.intersection(record["tool_calls"])]
                assert len(without_prerequisite) == len(matched)
                evidence["policy_conflict"] = {
                    "matching_traces_issuing_without_change_or_cancellation": len(without_prerequisite),
                    "policy": "Delay compensation is offered after the reservation is changed or cancelled.",
                    "public_task_goal": "Offer a $50 certificate for a delay; scenario does not ask to change or cancel.",
                }
            findings[key]["complete_archive_search"] = evidence
            findings[key]["complete_archive_trace_ref"] = "complete_review_replays.json"
            row["last_completed_stage"] = "complete archive replay and baseline eligibility review"
        else:
            findings.pop(key, None)
        row["complete_review_archive_replays"] = len(records)
        row["complete_review_clean_state_matches"] = len(clean)
    headers = list(rows[0])
    for column in ("complete_review_archive_replays", "complete_review_clean_state_matches"):
        if column not in headers:
            headers.append(column)
    with coverage_path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)
    write("remaining_review.json", findings)
    write("complete_review_summary.json", summary)


if __name__ == "__main__":
    main()
