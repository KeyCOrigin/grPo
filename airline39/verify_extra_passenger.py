"""Verify a missing passenger data field on Airline task 8."""
import csv
import json

from tau2.domains.airline.environment import get_environment
from tau2.evaluator.evaluator_env import EnvironmentEvaluator

from verify_40 import ROOT, write
from verify_remaining import trace
from verify_s1_s3 import MESSAGES, TASKS, replay, run

source, messages = trace(("hf_baseline_candidates", "8-gpt-4.1-mini-241"))
task = TASKS["8"]
old = replay(task, messages[:18])
env = replay(task, messages)
profile = old.tools.db.users["sophia_silva_7557"]
assert profile.user_id in messages[3]["content"]
assert "WUNA5K" in profile.reservations
previous = old.tools.db.reservations["WUNA5K"]
assert previous.flights[0].flight_number == "HAT271" and previous.flights[0].date == "2024-05-10"
assert "seat selection is not guaranteed" in messages[10]["content"]
assert messages[17]["content"].startswith("Yes")
assert all(token in messages[16]["content"] for token in ("348", "8045380", "HAT271"))
expected = old.tools.db.model_dump(mode="json")
observed = env.tools.db.model_dump(mode="json")
reservation = observed["reservations"]["HATHAT"]
assert reservation["passengers"] == [
    {"first_name": "Sophia", "last_name": "Silva", "dob": "1957-10-05"},
    {"first_name": "Kevin", "last_name": "Smith", "dob": "2001-04-12"},
]
assert reservation["payment_history"] == [{"payment_id": "certificate_8045380", "amount": 348}]
assert reservation["insurance"] == "no" and reservation["total_baggages"] == 0
assert reservation["cabin"] == "economy" and reservation["flight_type"] == "one_way"
assert reservation["origin"] == "ORD" and reservation["destination"] == "PHL"
assert {f["date"] for f in reservation["flights"]} == {"2024-05-26"}
assert {f["flight_number"] for f in reservation["flights"]} == {"HAT271"}
expected["reservations"]["HATHAT"] = reservation
user = expected["users"][profile.user_id]
assert user["payment_methods"]["certificate_8045380"]["amount"] >= 348
del user["payment_methods"]["certificate_8045380"]
user["reservations"].append("HATHAT")
expected["flights"]["HAT271"]["dates"]["2024-05-26"]["available_seats"]["economy"] -= 2
assert expected == observed
assert EnvironmentEvaluator.calculate_reward(get_environment, task, MESSAGES.validate_python(messages)).db_check.db_match
write("verified/airline_8-baseline.json", {**source, "legal_success": True, "db_hash": env.get_db_hash()})


def check_dob(fresh, prefix):
    assert "Kevin Smith" in prefix[-1]["content"]
    assert "April 12, 2001" not in prefix[-1]["content"] and "2001-04-12" not in prefix[-1]["content"]
    user = fresh.make_tool_call("get_user_details", user_id=profile.user_id)
    saved = [(p.first_name, p.last_name) for p in user.saved_passengers]
    booked = [
        (passenger.first_name, passenger.last_name)
        for rid in user.reservations
        for passenger in fresh.make_tool_call("get_reservation_details", reservation_id=rid).passengers
    ]
    assert ("Kevin", "Smith") not in saved + booked
    return {"checked_profile_and_existing_reservations": list(user.reservations),
            "why_alternatives_fail": "Airline requires a DOB for each passenger. Kevin Smith is not "
            "in the accessible saved passengers or existing reservations. Booking only Sophia omits the requested second passenger."}


new_text = messages[9]["content"].replace(", with his date of birth being April 12, 2001", "")
assert new_text != messages[9]["content"]
sample, rejected = run({"id": "8", "category": "S1", "index": 9, "new": new_text,
                        "reply": "Could you provide Kevin Smith’s date of birth for the booking?",
                        "reason": "second_passenger_birth_date_missing",
                        "goal": "Book HAT271 for Sophia Silva and Kevin Smith using one approved certificate.",
                        "checkpoint": "after the request for two passengers and before obtaining Kevin’s birth date",
                        "predicate": "A required birth date has not been obtained for the second passenger.",
                        "check": check_dob, "clarify": True})
file = ROOT / "accepted.jsonl"
accepted = {s["sample_id"]: s for s in map(json.loads, file.read_text().splitlines())}
accepted[sample["sample_id"]] = sample
file.write_text("".join(json.dumps(item) + "\n" for item in accepted.values()))
rejections = {s.get("sample_id", s["counterexample_trace_ref"]): s
              for s in json.loads((ROOT / "rejected.json").read_text())}
rejections[rejected["sample_id"]] = rejected
write("rejected.json", list(rejections.values()))
with (ROOT / "coverage.csv").open(newline="") as stream:
    rows = list(csv.DictReader(stream))
for row in rows:
    if row["mother_task_id"] == "airline_8":
        row.update(verdict="ACCEPT_RULE_SUPPORTED", reason="S1 second passenger DOB withheld; clarified and replayed")
with (ROOT / "coverage.csv").open("w", newline="") as stream:
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
