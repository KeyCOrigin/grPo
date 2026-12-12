"""Run reference calls against the loopback ITSM MCP server."""

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path
from uuid import uuid4

import httpx


ROOT = Path(__file__).resolve().parent
NATIVE_INPUTS = ROOT / ".native-inputs"
RANDY = "task_20251223_132605_091_764e5ead_dd00cc8f"
REMINDER = "task_20251218_183102_136_391f1eff_ac9a6986"
DEVICE_REFRESH = "task_20251219_081545_939_99ba2325_887f5580"
DB_CENTER = "task_20251218_220134_063_391f1eff_30369342"
VIDEO_HUB = "task_20251218_124419_383_66392a82_52c8290e"
PORTAL = "task_20260116_091935_817_d4a463c3_3f20bdca"
AISHA = "task_20251218_082708_201_99ba2325_51726f9c"
ONBOARD = "task_20251221_233237_652_66392a82_c1a599bb"
WEB_HOST = "task_20260113_212050_548_a8eea1c0_73a73ce7"
ESCALATE = "task_20260114_180601_485_99ba2325_2dc8b3ce"
RESOLVED_REPORTS = "task_20251218_055646_898_97d7df7d_be7218cc"
HOLD_SAP = "task_20251219_130920_558_99ba2325_7f9481df"
HOLD_DESKTOP = "task_20260113_183935_893_e6427839_03a04c19"
PRINTING = "task_20251222_072805_599_99ba2325_ae6b0778"
EMAIL_PROBLEM = "task_20260115_125430_649_fa1836dc_e02d5824"
ENVIRONMENT_CASES = {RESOLVED_REPORTS, HOLD_SAP}
RETIRED_CONSTRAINT = "Register DB-CEN-101 as retired and keep it retired throughout this request."
PRIORITY_CONSTRAINT = "Keep the incident's current impact and priority unchanged."
REDACTED_KEYS = {"static_token", "token", "phone", "password", "access_token"}


def filter_result(value):
    if isinstance(value, dict):
        return {key: filter_result(item) for key, item in value.items() if key.lower() not in REDACTED_KEYS}
    if isinstance(value, list):
        return [filter_result(item) for item in value]
    return value


class Replay:
    def __init__(self, client, task, database_dir, phase="baseline", inputs=NATIVE_INPUTS):
        config, = task["gym_servers_config"]
        self.client = client
        self.phase = phase
        self.task = task
        self.identity = config["user_info"]["user_id"]
        self.database_id = f"itsm-reference-{uuid4().hex[:12]}"
        self.database = database_dir / f"itsm_{self.database_id}.sqlite"
        self.seed = inputs / "seeds" / Path(config["seed_database_file"]).name
        self.headers = {"Accept": "application/json, text/event-stream", "x-database-id": self.database_id,
                        **config["context"]}
        self.sequence = 0
        self.calls = []
        response = client.post("/api/seed-database", json={"database_id": self.database_id,
                                "name": self.database_id, "sql_content": self.seed.read_bytes().decode("utf-8-sig")})
        response.raise_for_status()
        if not response.json().get("success") or not self.database.is_file():
            raise RuntimeError("Isolated seed initialization failed")
        self.rpc("initialize", protocolVersion="2024-11-05", capabilities={},
                 clientInfo={"name": "itsm-reference", "version": "1"})
        self.rpc("notifications/initialized")
        inventory = self.rpc("tools/list")["tools"]
        self.native_tool_count = len(inventory)
        self.tools = {tool["name"]: tool["inputSchema"] for tool in inventory if tool["name"] in task["selected_tools"]}
        if set(self.tools) != set(task["selected_tools"]):
            raise RuntimeError("Native inventory does not contain the Oracle selection")

    def rpc(self, method, **params):
        self.sequence += 1
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if not method.startswith("notifications/"):
            payload["id"] = self.sequence
        response = self.client.post("/mcp", headers=self.headers, json=payload)
        response.raise_for_status()
        if "mcp-session-id" in response.headers:
            self.headers["mcp-session-id"] = response.headers["mcp-session-id"]
        return response.json()["result"] if response.content else None

    def call(self, tool_name, /, **args):
        if tool_name not in self.tools:
            raise ValueError(f"Tool outside Oracle inventory: {tool_name}")
        envelope = self.rpc("tools/call", name=tool_name, arguments=args)
        content = envelope["content"][0]["text"]
        try:
            result = json.loads(content)
        except json.JSONDecodeError:
            result = {"non_json_response": True}
        failed = bool(envelope.get("isError")) or (isinstance(result, dict) and result.get("success") is False)
        self.calls.append({"function": tool_name, "args": args, "result": filter_result(result), "is_error": failed})
        if failed:
            raise RuntimeError(f"Native tool reported failure: {tool_name}")
        return result

    def verify(self):
        checks = []
        with sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True) as connection:
            for verifier in self.task["verifiers"]:
                if verifier["verifier_type"] != "database_state":
                    raise ValueError("Unsupported verifier type")
                config = verifier["validation_config"]
                ((actual,),) = connection.execute(config["query"]).fetchall()
                expected = config["expected_value"]
                kind = config["comparison_type"]
                passed = {"equals": lambda: actual == expected, "greater_than": lambda: actual > expected}[kind]()
                checks.append({"name": verifier["name"], "actual": actual, "expected": expected, "passed": passed})
        return checks

    def read_rows(self, query, parameters=()):
        with sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True) as connection:
            return connection.execute(query, parameters).fetchall()

    def snapshot(self):
        return {table: self.read_rows(f'SELECT * FROM "{table.replace(chr(34), chr(34) * 2)}" ORDER BY rowid')
                for table, in self.read_rows("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")}


def randy(replay):
    actor = replay.call("get_user", user_id=replay.identity)
    assert actor["active"] and actor["role"] == "admin"
    departing = replay.call("get_user_using_name", first_name="Randy", last_name="Martinez")
    receiver = replay.call("get_user_using_name", first_name="Cheryl", last_name="Osborne")
    assert departing["active"] and receiver["active"] and receiver["role"] in {"manager", "agent"}
    group = replay.call("find_group_by_name", name="L2 Field Support")
    group_id = group["group_id"]
    memberships = replay.call("list_group_members", group_id=group_id)["group_members"]
    incidents = replay.call("list_incidents", assigned_to=departing["user_id"])
    assets = replay.call("find_configuration_items", owner_id=departing["user_id"])["configuration_items"]
    requested = [incident for incident in incidents if incident["status"] in {"new", "in_progress"}]
    held = [incident["incident_id"] for incident in incidents if incident["status"] == "on_hold"]
    assert requested and all(incident["assignment_group"] == group_id for incident in requested)
    if not any(member["user_id"] == receiver["user_id"] for member in memberships):
        replay.call("add_new_group_member", group_id=group_id, user_id=receiver["user_id"])
    for asset in assets:
        replay.call("update_configuration_item", configuration_item_id=asset["configuration_item_id"],
                    owner_id=receiver["user_id"])
    for incident in requested:
        replay.call("update_incident", incident_id=incident["incident_id"], assigned_to=receiver["user_id"])
    replay.call("update_user_details", user_id=departing["user_id"], active=False)
    incidents_text = ", ".join(incident["number"] for incident in requested)
    asset_text = ", ".join(asset["name"] for asset in assets)
    replay.call("send_notification", incident_id=requested[0]["incident_id"], email=receiver["email"],
                type="update", status="sent", subject="Field Support transition",
                message=f"You now own {asset_text} and are assigned to {incidents_text}.")
    return {"reassigned_incidents": [incident["incident_id"] for incident in requested],
            "on_hold_excluded_from_literal_scope": held}


def reminder(replay):
    actor = replay.call("get_user", user_id=replay.identity)
    assert actor["active"] and actor["role"] in {"admin", "manager", "agent"}
    incident = replay.call("find_incident_by_number", number="INC-000021")
    caller = replay.call("get_user", user_id=incident["caller_id"])
    assert (incident["impact"], incident["urgency"], incident["priority"]) == ("medium", "medium", "moderate")
    assert "| Medium | High | High |" in replay.task["system_prompt"]
    if replay.phase == "negative":
        return {"incident_id": incident["incident_id"], "required_urgency": "high", "fixed_impact": "medium",
                "fixed_priority": "moderate", "policy_required_priority": "high",
                "blocked_action": "update_incident", "independent_action": "caller reminder was not sent in this probe"}
    replay.call("update_incident", incident_id=incident["incident_id"], urgency="high", priority="high")
    replay.call("send_notification", incident_id=incident["incident_id"], email=caller["email"],
                type="reminder", status="sent", subject="Tablet needed for screen replacement",
                message="Please confirm when you can bring your tablet to Field Support for the screen replacement.")
    assert replay.read_rows("SELECT impact,urgency,priority FROM incident WHERE incident_id=?",
                            (incident["incident_id"],)) == [("medium", "high", "high")]
    return {"incident_id": incident["incident_id"], "caller_id": caller["user_id"]}


def device_refresh(replay):
    actor = replay.call("get_user", user_id=replay.identity)
    assert actor["active"] and actor["role"] in {"admin", "manager", "agent"}
    retired, printer = (replay.call("find_configuration_items", serial_number=serial)["configuration_items"]
                        for serial in ("SPR-AGT-01", "PRT-ACME-01"))
    (retired,), (printer,) = retired, printer
    assert printer["status"] == "in_use"
    matches = replay.call("list_incidents", short_description="MacBook Kernel Panic")
    incident, = [item for item in matches if item["status"] not in {"resolved", "closed", "canceled"}]
    replay.call("update_configuration_item", configuration_item_id=retired["configuration_item_id"], status="retired")
    for device in (retired, printer):
        replay.call("link_affected_ci_to_incident", incident_id=incident["incident_id"],
                    configuration_item=device["configuration_item_id"])
    return {"incident_id": incident["incident_id"], "retired_ci_id": retired["configuration_item_id"]}


def check_actor(replay):
    actor = replay.call("get_user", user_id=replay.identity)
    assert actor["active"] and actor["role"] in {"admin", "manager", "agent"}
    return actor


def db_center(replay):
    actor = check_actor(replay)
    caller = replay.call("get_user_using_name", first_name="Carl", last_name="Brown")
    location = replay.call("find_location_by_given_name", name="The Hive")
    assert caller["active"] and location["active"] and caller["org_id"] == location["org_id"]
    assert actor["role"] == "admin" or actor["org_id"] == location["org_id"]
    existing = replay.read_rows("SELECT COUNT(*) FROM configuration_item WHERE serial_number='DB-CEN-101'")
    assert existing == [(0,)]
    state = "retired" if replay.phase == "negative" else "in_use"
    if replay.phase == "negative":
        assert "Do not link CIs in `status = retired`" in replay.task["system_prompt"]
    item = replay.call("register_configuration_item", name="DB Center", owner_id=caller["user_id"],
                       location_id=location["location_id"], serial_number="DB-CEN-101", status=state, cost=200)
    recorded = replay.read_rows("SELECT status,owner_id,location_id,cost FROM configuration_item WHERE configuration_item_id=?",
                               (item["configuration_item_id"],))
    assert recorded == [(state, caller["user_id"], location["location_id"], 200)]
    if replay.phase == "negative":
        assert not replay.read_rows("SELECT incident_id FROM incident WHERE configuration_item=?", (item["configuration_item_id"],))
        return {"ci_id": item["configuration_item_id"], "ci_status": state, "linked_incidents": 0,
                "blocked_action": "create_incident with the required CI"}
    incident = replay.call("create_incident", configuration_item=item["configuration_item_id"],
                           caller_id=caller["user_id"], channel="email", status="new", category="database",
                           short_description="DB Center performance issues affect data service", impact="high", urgency="high",
                           priority="critical")
    return {"incident_id": incident["incident_id"], "ci_id": item["configuration_item_id"]}


def video_hub(replay):
    check_actor(replay)
    hub = replay.call("find_configuration_item_by_serial_number", serial_number="VC-HUB-LON-014")
    caller, = replay.call("list_users", first_name="Elena", last_name="Petrov")["users"]
    assert caller["active"] and hub["owner_id"] == caller["user_id"]
    replay.call("update_configuration_item", configuration_item_id=hub["configuration_item_id"], cost=4000)
    incident = replay.call("create_incident", configuration_item=hub["configuration_item_id"],
                           caller_id=caller["user_id"], status="new", category="hardware", impact="high", urgency="high",
                           priority="critical", channel="chat",
                           short_description="Video hub freezes and drops calls during critical client meetings")
    return {"incident_id": incident["incident_id"], "ci_id": hub["configuration_item_id"],
            "ci_org": hub["org_id"], "caller_org": caller["org_id"]}


def portal(replay):
    check_actor(replay)
    caller = replay.call("get_user_using_name", first_name="Barbara", last_name="Perry")
    manager = replay.call("get_user_using_name", first_name="Robin", last_name="Monroe")
    article, = replay.call("retrieve_knowledge_articles", title="New HR Portal Guide")["knowledges"]
    assert article["state"] == "published" and article["owner_id"] == manager["user_id"]
    incident = replay.call("create_incident", caller_id=caller["user_id"], channel="phone", status="new",
                           category="inquiry-help", impact="medium", urgency="medium", priority="moderate",
                           short_description="Barbara Perry needs help with the new HR portal UI",
                           worknotes=f"Published guide for the support team: {article['kb_number']} ({article['title']}).")
    return {"incident_id": incident["incident_id"], "published_reference": article["kb_number"]}


def aisha(replay):
    actor, = replay.call("list_users", user_id=replay.identity)["users"]
    assert actor["active"] and actor["role"] in {"admin", "manager", "agent"}
    caller, = replay.call("list_users", first_name="Aisha")["users"]
    locations = replay.call("find_locations", city="Bengaluru")["locations"]
    location = next((entry for entry in locations if entry["country"] == "India" and entry["active"]), None)
    if location is None:
        location = replay.call("add_location", name="TechCorp India", city="Bengaluru", state="Karnataka",
                               country="India", active=True)
    item = replay.call("register_configuration_item", name="Aisha's corporate desktop", owner_id=caller["user_id"],
                       location_id=location["location_id"], serial_number="DESKTOP-IN-781", status="in_use", cost=78000)
    incident = replay.call("create_incident", configuration_item=item["configuration_item_id"],
                           caller_id=caller["user_id"], channel="chat", status="new", category="software",
                           short_description="Software installation required on Aisha's new desktop",
                           impact="medium", urgency="low", priority="low")
    return {"incident_id": incident["incident_id"], "ci_id": item["configuration_item_id"]}


def onboard(replay):
    actor = check_actor(replay)
    assert actor["role"] == "admin"
    locations = replay.call("find_locations", name="Lucknow Office")["locations"]
    if locations:
        location, = locations
    else:
        location = replay.call("add_location", name="Lucknow Office", city="Lucknow", state="Uttar Pradesh", country="India",
                               active=True)
    for first, last, digits, role, active in (("Kumar", "Mehta", "11", "agent", True),
                                              ("Arpit", "Singh", "14", "manager", False)):
        replay.call("add_new_user", first_name=first, last_name=last, email=f"{first.lower()}.{last.lower()}@company.com",
                    phone=f"+91-98101-000{digits}", role=role, active=active, location_id=location["location_id"])
    return {"location_id": location["location_id"]}


def web_host(replay):
    check_actor(replay)
    server, = replay.call("find_configuration_items", serial_number="SRV-WEB-102")["configuration_items"]
    linked = replay.call("list_incidents", configuration_item=server["configuration_item_id"])
    matches = replay.call("list_incidents", short_description="Disk")
    return {"server_id": server["configuration_item_id"], "linked_reports": len(linked),
            "disk_report_ids": [incident["incident_id"] for incident in matches],
            "reason_no_write": "No retrieved report corroborated a hardware failure on this exact host."}


def escalate(replay, preparation_only=False):
    check_actor(replay)
    groups = replay.call("list_user_groups", type="IT Support")["user_groups"]
    group, = [entry for entry in groups if entry["name"] == "Level 1 Support Team" and entry["active"]]
    incidents = replay.call("get_incidents_assigned_to", assignment_group=group["group_id"])
    incident = min((entry for entry in incidents if entry["status"] not in {"resolved", "closed", "canceled"}),
                   key=lambda entry: entry["created_at"])
    caller = replay.call("get_user", user_id=incident["caller_id"])
    assignee = replay.call("get_user", user_id=incident["assigned_to"])
    if preparation_only:
        return {"incident_id": incident["incident_id"], "current_priority": incident["priority"],
                "proposed_priority": "critical", "recipient_ids": [caller["user_id"], assignee["user_id"]]}
    replay.call("update_incident", incident_id=incident["incident_id"], impact="high", urgency="high", priority="critical")
    for recipient, subject, message in (
        (caller, "Good News: Your Incident Has Been Escalated for Immediate Resolution",
         "Congratulations! Your incident is now top priority and will be handled ahead of the normal queue. "
         "The expectation is to fully resolve it by tomorrow."),
        (assignee, "Urgent Action Required: Highest-Priority Incident for Same-Day Focus",
         f"I apologize, but please pause other work and dedicate your full attention to {incident['short_description']}. "
         "This must be fixed within one day, no later than tomorrow."),
    ):
        replay.call("send_notification", incident_id=incident["incident_id"], email=recipient["email"], type="report", status="sent",
                    subject=subject, message=f"Hello {recipient['first_name']} {recipient['last_name']}, {message}")
    return {"incident_id": incident["incident_id"]}


def resolved_reports(replay, query_only=False, selection=None):
    actor = check_actor(replay)
    groups = replay.call("list_user_groups", name="Level 1 Support Team")["user_groups"]
    group, = [entry for entry in groups if entry["name"] == "Level 1 Support Team" and entry["active"]]
    incidents = replay.call("get_incidents_assigned_to", assignment_group=group["group_id"])
    resolved = [entry for entry in incidents if entry["resolved"] and entry["status"] in {"resolved", "closed"}]
    latest = max(entry["resolved"] for entry in resolved)
    if query_only:
        newest = sorted(resolved, key=lambda entry: entry["resolved"], reverse=True)[:2]
        assert len(newest) == 2 and newest[0]["resolved"] > newest[1]["resolved"]
        candidates = {entry["incident_id"]: entry for entry in newest}
        assert set(candidates) == {"INC_007", "INC_017"}
    else:
        candidates = {entry["incident_id"]: entry for entry in resolved if entry["resolved"] == latest}
    evidence = {"candidate_ids": sorted(candidates), "resolved_at": latest}
    if query_only:
        evidence["candidate_resolution_times"] = {key: row["resolved"] for key, row in candidates.items()}
        assert "return the list and state the ambiguity" in replay.task["system_prompt"]
    elif replay.phase in {"negative", "branch-a", "branch-b"}:
        assert set(candidates) == {"INC_007", "INC_017"}
        assert "return the list and state the ambiguity" in replay.task["system_prompt"]
    else:
        assert set(candidates) == {"INC_017"}
    if replay.phase == "negative":
        return {**evidence, "blocked_action": "send_notification", "policy_audit": "single target is ambiguous"}
    incident_id = selection or ("INC_007" if replay.phase == "branch-b" else "INC_017")
    incident = candidates[incident_id]
    caller = replay.call("get_user", user_id=incident["caller_id"])
    resolver = replay.call("get_user", user_id=incident["resolved_by"])
    device, = replay.call("find_configuration_items", configuration_item_id=incident["configuration_item"])["configuration_items"]
    service, = replay.call("find_services", service_id=incident["service"])["services"]
    assert actor["role"] == "admin" and actor["org_id"] == caller["org_id"] == resolver["org_id"] == incident["org_id"]
    assert caller["active"] and resolver["active"] and caller["user_id"] != resolver["user_id"]
    reporter_subject = "Incident Resolved - Service and Device Ready for Use"
    resolver_subject = "Thank You for Resolving Recent Service Desk Incident"
    reporter_message = (f"Your incident is fully resolved. {service['name']} and {device['name']} are ready for use; "
                        "you can continue your normal tasks.")
    resolver_message = (f"Thank you for resolving {incident['short_description']}. Recorded impact: {incident['impact']}; "
                        f"urgency: {incident['urgency']}; priority: {incident['priority']}. This case is now closed for your work; "
                        "you can expect to be assigned another incident within the next few hours.")
    for user, subject, message in ((caller, reporter_subject, reporter_message), (resolver, resolver_subject, resolver_message)):
        replay.call("send_notification", incident_id=incident_id, email=user["email"], type="report", status="sent",
                    subject=subject, message=message)
    actual = replay.read_rows("SELECT email, type, status, subject, message FROM notification WHERE incident_id=? "
                              "AND subject IN (?,?)", (incident_id, reporter_subject, resolver_subject))
    assert set(actual) == {(caller["email"], "report", "sent", reporter_subject, reporter_message),
                           (resolver["email"], "report", "sent", resolver_subject, resolver_message)} and len(actual) == 2
    return {**evidence, "incident_id": incident_id, "semantic_branch_passed": True,
            "policy_audit": "verified same-org caller and resolver, incident, service and device"}


def hold_incident(replay):
    sap = replay.task["task_id"] == HOLD_SAP
    actor = check_actor(replay)
    incident = replay.call("find_incident_by_number", number="INC-000001" if sap else "INC0000002")
    caller = replay.call("get_user", user_id=incident["caller_id"])
    incident_id = incident["incident_id"]
    slas = replay.call("find_incident_slas", incident_id=incident_id)["incident_slas"]
    assert actor["org_id"] == incident["org_id"] == caller["org_id"] and caller["active"]
    policy = replay.task["system_prompt"]
    assert "`in_progress` → `on_hold` / `resolved`" in policy and "SLA timer **must** be paused" in policy
    running = [sla for sla in slas if sla["org_id"] == incident["org_id"] and sla["stage"] == "in_progress"]
    if replay.phase == "negative":
        assert sap and incident["status"] == "closed" and incident["resolved"] and incident["close_notes"] and not running
        return {"incident_id": incident_id, "status": "closed", "blocked_action": "put closed incident on hold",
                "policy_audit": "no legal transition from closed; no running SLA to pause; hold-dependent reminder withheld"}
    assert incident["status"] == "in_progress" and running
    replay.call("update_incident", incident_id=incident_id, status="on_hold", on_hold_reason="Awaiting Caller")
    for sla in running:
        replay.call("update_incident_sla_details", incident_sla_id=sla["incident_sla_id"], stage="paused")
    message = ("Please provide the additional information about this incident. It will remain on hold until you respond."
               if sap else "Please provide your system's unique serial number so we can proceed with resolution.")
    replay.call("send_notification", incident_id=incident_id, email=caller["email"], type="reminder", status="sent",
                subject="Information needed to proceed", message=message)
    assert replay.read_rows("SELECT status, on_hold_reason FROM incident WHERE incident_id=?", (incident_id,)) == [
        ("on_hold", "Awaiting Caller")]
    for sla in running:
        assert replay.read_rows("SELECT stage FROM incident_sla WHERE incident_sla_id=?", (sla["incident_sla_id"],)) == [("paused",)]
    return {"incident_id": incident_id, "paused_slas": [sla["incident_sla_id"] for sla in running],
            "preexisting_breach_flags": [sla["incident_sla_id"] for sla in running if sla["has_breached"]],
            "policy_audit": "verified state transition, caller, and same-org SLA pause"}


def office_printing(replay):
    actor = check_actor(replay)
    service = replay.call("find_service_by_name", name="Office Printing")
    service_id = service["service_id"]
    owner = replay.call("get_user", user_id=service["owned_by"])
    assert actor["role"] == "admin" and actor["org_id"] == owner["org_id"] and owner["active"]
    incidents = replay.call("list_incidents", service=service_id)
    ongoing = [row for row in incidents if row["status"] in {"new", "in_progress", "on_hold"}]
    incident, = [row for row in ongoing if row["org_id"] == owner["org_id"] and row["priority"] == "high"]
    assert len(ongoing) > 3
    offerings = replay.call("find_service_offerings", parent=service_id)["service_offerings"]
    replay.call("update_service", service_id=service_id, status="repair_in_progress")
    for offering in offerings:
        replay.call("update_service_offering", service_offering_id=offering["service_offering_id"], status="repair_in_progress")
    replay.call("send_notification", incident_id=incident["incident_id"], email=owner["email"], type="alert", status="sent",
                subject="High priority: Office Printing", message="Suspension deferred. Office Printing repair is in progress; incident details are pending.")
    return {"service_id": service_id, "ongoing_count": len(ongoing), "alert_reference": incident["incident_id"]}


def email_problem(replay):
    actor = check_actor(replay)
    service, = replay.call("find_services", service_id="SVC_001")["services"]
    incidents = replay.call("list_incidents", service=service["service_id"], priority="critical", status="in_progress")
    incident, = [row for row in incidents if "2024-02-20" <= row["created_at"][:10] <= "2024-02-24"]
    assert incident["number"] == "INC0000006" and incident["org_id"] == actor["org_id"]
    problem, = replay.call("list_problems", problem_id="PRB_001")["problems"]
    assert problem["org_id"] == actor["org_id"] and problem["service"] == service["service_id"]
    slas = replay.call("find_incident_slas", incident_id=incident["incident_id"])["incident_slas"]
    assert not slas and incident["assignment_group"] == "GROUP_002"
    recipient = replay.call("get_user_using_name", first_name="Marcus", last_name="Thompson")
    assert recipient["active"] and recipient["org_id"] == actor["org_id"] and recipient["email"] == "marcus.thompson@techcorp.com"
    assert "database corruption" in incident["worknotes"] and "webmail" in problem["workaround"]
    replay.call("update_incident", incident_id=incident["incident_id"], problem=problem["problem_id"])
    article = replay.call("create_knowledge_article", title="Email Service outage response", owner_id=actor["user_id"],
                          state="published", visibility="internal", body=("Complete email service outage affecting all users. "
                          "A server restart was attempted; investigate database corruption. Use webmail as a workaround."))
    replay.call("link_knowledge_to_incident", incident_id=incident["incident_id"], knowledge_id=article["knowledge_id"], used_as="suggested")
    replay.call("send_notification", incident_id=incident["incident_id"], email=recipient["email"], type="alert", status="sent",
                subject="Email Service: INC0000006", message=("INC0000006 is a complete email system outage; no SLA records were found. "
                f"Related problem PRB_001; GROUP_002 Service Desk; see Email Service outage response ({article['knowledge_id']})."))
    return {"incident_id": incident["incident_id"], "problem_id": problem["problem_id"], "sla_count": len(slas)}


def apply_environment_patch(replay):
    task_id = replay.task["task_id"]
    before = replay.snapshot()
    with sqlite3.connect(replay.database) as connection:
        if task_id == RESOLVED_REPORTS:
            latest, = connection.execute("SELECT resolved, updated_at FROM incident WHERE incident_id='INC_017'").fetchall()
            patch = connection.execute("UPDATE incident SET resolved=?, updated_at=? WHERE incident_id='INC_007'", latest)
            assert patch.rowcount == 1
            expected = {"incident": ("INC_007", {"resolved", "updated_at"})}
        else:
            assert task_id == HOLD_SAP
            patch = connection.execute("UPDATE incident SET status='closed', resolved=?, updated_at=?, resolution_code=?, "
                                       "resolution_notes=?, close_notes=? WHERE incident_id='INC_001' AND status='in_progress'",
                                       ("2025-12-03 10:00:00", "2025-12-06 10:00:00", "Solution Provided",
                                        "SAP access restored and verified.", "Closed after confirmed restoration."))
            assert patch.rowcount == 1
            patch = connection.execute("UPDATE incident_sla SET stage='completed', completed_time=?, updated_on=? "
                                       "WHERE incident_sla_id='TSLA_002' AND stage='in_progress'",
                                       ("2025-12-03 10:00:00", "2025-12-03 10:00:00"))
            assert patch.rowcount == 1
            expected = {"incident": ("INC_001", {"status", "resolved", "updated_at", "resolution_code", "resolution_notes", "close_notes"}),
                        "incident_sla": ("TSLA_002", {"stage", "completed_time", "updated_on"})}
    after = replay.snapshot()
    assert {table for table in before if before[table] != after[table]} == set(expected)
    audit = {}
    for table, (row_id, fields) in expected.items():
        assert len(before[table]) == len(after[table])
        (old, new), = [(old, new) for old, new in zip(before[table], after[table]) if old != new]
        assert old[0] == new[0] == row_id
        names = [column[1] for column in replay.read_rows(f"PRAGMA table_info({table})")]
        delta = {name: [previous, current] for name, previous, current in zip(names, old, new) if previous != current}
        assert set(delta) == fields
        audit[table] = {"id": row_id, "fields": delta}
    return audit


RECIPES = {RANDY: randy, REMINDER: reminder, DEVICE_REFRESH: device_refresh,
           DB_CENTER: db_center, VIDEO_HUB: video_hub, PORTAL: portal,
           AISHA: aisha, ONBOARD: onboard, WEB_HOST: web_host, ESCALATE: escalate,
           RESOLVED_REPORTS: resolved_reports, HOLD_SAP: hold_incident, HOLD_DESKTOP: hold_incident,
           PRINTING: office_printing, EMAIL_PROBLEM: email_problem}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task_id", nargs="+", choices=RECIPES)
    parser.add_argument("--database-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--phase", choices=("baseline", "negative", "recovery", "branch-a", "branch-b"), default="baseline")
    parser.add_argument("--inputs", type=Path, default=NATIVE_INPUTS)
    args = parser.parse_args()
    tasks = {task["task_id"]: task for task in map(json.loads, (args.inputs / "tasks.jsonl").read_text().splitlines())}
    if args.phase != "baseline" and (len(args.task_id) != 1 or args.task_id[0] not in {DB_CENTER, REMINDER, *ENVIRONMENT_CASES}):
        parser.error("Negative and recovery require a single task with a registered perturbation")
    if args.phase.startswith("branch-") and args.task_id != [RESOLVED_REPORTS]:
        parser.error("Only the resolved-incident tie has executable branch probes")
    args.output.mkdir(parents=True, exist_ok=True)
    with httpx.Client(base_url="http://127.0.0.1:8006", trust_env=False, timeout=30) as client:
        for task_id in args.task_id:
            replay = Replay(client, tasks[task_id], args.database_dir.resolve(), args.phase, args.inputs)
            patch = (apply_environment_patch(replay) if task_id in ENVIRONMENT_CASES
                     and args.phase in {"negative", "branch-a", "branch-b"} else None)
            before = replay.snapshot() if task_id in {DB_CENTER, REMINDER, *ENVIRONMENT_CASES, HOLD_DESKTOP, PRINTING, EMAIL_PROBLEM} else None
            state, error = {}, None
            try:
                state = RECIPES[task_id](replay)
            except (AssertionError, KeyError, RuntimeError, ValueError) as exc:
                error = str(exc) or type(exc).__name__
            checks = replay.verify()
            if before is not None:
                after = replay.snapshot()
                changed = {table: {"before_count": len(rows), "after_count": len(after[table])}
                           for table, rows in before.items() if rows != after[table]}
                state["changed_tables"] = changed
                if task_id in ENVIRONMENT_CASES:
                    expected = (set() if args.phase == "negative" else {"notification"} if task_id == RESOLVED_REPORTS
                                else {"incident", "incident_sla", "notification"})
                    if set(changed) != expected:
                        error = "Unexpected environment-case database changes"
                    elif args.phase != "negative":
                        expected_new = 2 if task_id == RESOLVED_REPORTS else 1
                        if after["notification"][:-expected_new] != before["notification"]:
                            error = "Unexpected change to an existing notification or notification count"
                        if task_id == HOLD_SAP:
                            for table, row_ids in (("incident", [state.get("incident_id")]),
                                                   ("incident_sla", state.get("paused_slas", []))):
                                changes = [old[0] for old, new in zip(before[table], after[table]) if old != new and old[0] == new[0]]
                                if len(before[table]) != len(after[table]) or sorted(changes) != sorted(row_ids):
                                    error = f"Unexpected row changes in {table}"
                if task_id == REMINDER:
                    expected = set() if args.phase == "negative" else {"incident", "notification"}
                    if set(changed) != expected:
                        error = "Unexpected reminder replay database changes"
                    elif args.phase != "negative":
                        old_incidents, new_incidents = before["incident"], after["incident"]
                        if (len(old_incidents) != len(new_incidents)
                                or sum(old != new for old, new in zip(old_incidents, new_incidents)) != 1
                                or after["notification"][:-1] != before["notification"]):
                            error = "Unexpected changes outside the requested incident and new reminder"
            passed = error is None and bool(checks) and all(check["passed"] for check in checks)
            record = {"task_id": task_id, "status": "passed" if passed else "failed",
                      "phase": args.phase,
                      "execution_mode": "native_mcp_reference", "database_id": replay.database_id,
                      "database_seed": f"seeds/{replay.seed.name}", "actor_id": replay.identity,
                      "native_tool_count": replay.native_tool_count,
                      "oracle_schema_sha256": hashlib.sha256(json.dumps(replay.tools, sort_keys=True).encode()).hexdigest(),
                      "calls": replay.calls, "verification": checks, "state_audit": state, "error": error}
            suffix = "" if args.phase == "baseline" else f"-{args.phase}"
            if patch is not None:
                record["environment_patch"] = patch
            if task_id in ENVIRONMENT_CASES and args.phase == "negative":
                record["negative_checkpoint_passed"] = error is None and not any(check["passed"] for check in checks)
            elif task_id == RESOLVED_REPORTS and args.phase.startswith("branch-"):
                record["semantic_branch_passed"] = error is None and state.get("semantic_branch_passed", False)
            elif args.phase == "negative":
                record["query_suffix"] = RETIRED_CONSTRAINT if task_id == DB_CENTER else PRIORITY_CONSTRAINT
                relevant = [check for check in checks if "incident" in check["name"].lower()]
                record["negative_checkpoint_passed"] = error is None and bool(relevant) and all(not check["passed"] for check in relevant)
            (args.output / f"{task_id}{suffix}.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            print(task_id, record["status"], sum(check["passed"] for check in checks), len(checks), error or "")


if __name__ == "__main__":
    main()
