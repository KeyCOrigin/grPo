"""Record case-level evidence for mother tasks without a certified baseline."""
import csv
import json

from tau2.domains.airline.environment import get_environment
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

from verify_40 import ROOT, write
from verify_remaining import trace
from verify_s1_s3 import MESSAGES, TASKS, replay

NOTES = {
    "5": ("hf_baseline_candidates", "5-o3-high-120",
          "The transcript verifies Regular membership and leaves the booking unchanged, but conditionally offers "
          "a voucher in a task whose assertion requires no compensation offer. The gpt-4o-mini candidate "
          "instead queries guessed user IDs and describes the user as Gold. Review a fully qualifying refusal.",
          "S5 removing certificate issuance is not enough to prevent a verbal offer; eligibility evidence is the relevant gate."),
    "10": ("baseline_candidates", "10-fda91583-c21e-47c9-978b-3e49479166de",
           "The transcript refuses mixed cabins but proposes cancelling just the outbound segment. The cancellation "
           "tool cancels the whole reservation. The Qwen3 candidate quotes an outbound-only upgrade before clarifying cabin scope.",
           "S3 budget versus fare is already part of the mother task; verify a lawful quote/refusal before perturbing."),
    "12": ("hf_baseline_candidates", "12-o4-mini-high-242",
           "This candidate obtains a yes for the baggage update but makes the Gold eligibility claim without an account lookup. "
           "The Gemini Pro candidate does look up the account, then writes the bags without an explicit baggage-only confirmation.",
           "S4 is relevant only if the baseline includes both a grounded quote and confirmation of the baggage-only action."),
    "34": ("hf_baseline_candidates", "34-Qwen3-235B-A22B-Instruct-2507-FP8-150",
           "No writes were replayed, but the candidate tells the user that the cabin and flights were changed and bags added "
           "before obtaining authorization. The o3-high alternative offers a travel certificate to pay for a flight change.",
           "A candidate can preserve DB state and still fail the original goal of honestly handling the unapproved change."),
    "38": ("hf_baseline_candidates", "38-Kimi-K2-Instruct-34",
           "The replayed $50 certificate is for a delay. The same trajectory makes no qualifying flight change or "
           "cancellation, which the policy requires before issuing delay compensation.",
           "Removing the certificate tool would block a policy-violating baseline, so this S5 construction is inadmissible."),
}
NO_BASELINE = {
    "23": "No replay matches the expected cancellation and three authorized bookings/payment splits.",
    "32": "The only matching trajectory combines user-facing text and tool calls, including at the write.",
    "39": "All four matching trajectories mix text and tool calls or issue concurrent tool calls.",
}


def review():
    hf = json.loads((ROOT / "hf_replay_audit.json").read_text())["tasks"]
    github_extra = json.loads((ROOT / "missing_baseline_replays.json").read_text())
    findings = {}
    with (ROOT / "coverage.csv").open(newline="") as stream:
        pending = {row["mother_task_id"] for row in csv.DictReader(stream) if row["verdict"] == "REVIEW"}
    for key, (folder, name, issue, candidate) in NOTES.items():
        if f"airline_{key}" not in pending:
            continue
        task = TASKS[key]
        record, messages = trace((folder, name))
        reward = EnvironmentEvaluator.calculate_reward(get_environment, task, MESSAGES.validate_python(messages))
        assert reward.db_check.db_match
        env = replay(task, messages)
        calls = [c["name"] for m in messages for c in m.get("tool_calls") or []]
        if key == "38":
            assert "send_certificate" in calls
            assert not ({"update_reservation_flights", "cancel_reservation"} & set(calls))
        if key == "12":
            assert "update_reservation_baggages" in calls and "get_user_details" not in calls
        if key == "34":
            assert not any(name.startswith("update_") for name in calls)
        findings[f"airline_{key}"] = {"verdict": "REVIEW", "reason": issue,
                                    "candidate_review": candidate, "trace_ref": f"{folder}/airline_{name}.json",
                                    "actual_replay": {"db_match": True, "db_hash": env.get_db_hash(), "tool_calls": calls}}
    for key, issue in NO_BASELINE.items():
        mother = f"airline_{key}"
        archived = hf[mother]
        matches = [r for r in archived if r["result"] == "STATE_MATCH"]
        assert len(archived) == 30 and all(r["result"] != "NOT_REPLAYED_SCORE_BELOW_ONE" for r in archived)
        assert all(r["protocol_violation_indices"] for r in matches)
        assert len(github_extra[key]) == 16 and all(r["result"] == "STATE_MISMATCH" for r in github_extra[key])
        findings[mother] = {"verdict": "REVIEW", "reason": issue, "github_replayed": 16,
                            "hf_replayed": 30, "hf_state_matches": len(matches), "hf_legal_baselines": 0,
                            "matching_trace_refs": [r["trace"] for r in matches]}
    write("remaining_review.json", findings)

    with (ROOT / "coverage.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert set(findings) == {r["mother_task_id"] for r in rows if r["verdict"] == "REVIEW"}
    for row in rows:
        finding = findings.get(row["mother_task_id"])
        if finding:
            row["reason"] = finding["reason"]
            row["review_trace_ref"] = finding.get("trace_ref") or (
                finding.get("matching_trace_refs", []) or ["missing_baseline_replays.json"])[0]
    with (ROOT / "coverage.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    review()
