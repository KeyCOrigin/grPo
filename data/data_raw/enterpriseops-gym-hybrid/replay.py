"""Replay fixed Oracle tool calls with a distinct native database per gym."""

import argparse
import hashlib
import json
import operator
import re
import sqlite3
from contextlib import ExitStack
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx


ROOT = Path(__file__).resolve().parent
NATIVE_INPUTS = ROOT / ".native-inputs"
REDACT = re.compile(r"token|password|authorization|secret", re.I)
ITSM = "gym-itsm-mcp"
DRIVE = "gym-google-drive-mcp"
ASSET = "task_20251222_124541_619_64a4ebb9_abb23ceb"
CLOUD = "task_20251221_222713_409_64a4ebb9_9915366d"
NOVA = "task_20260113_141825_482_911d75d7_ecab6320"
CSM = "sn-csm-server"
CALENDAR = "gym-calendar"
WARRANTY = "task_20251215_113102_438_df2c536d_49cda522"


def scrub(value):
    if isinstance(value, dict):
        return {key: scrub(item) for key, item in value.items() if not REDACT.search(key)}
    if isinstance(value, list):
        return [scrub(item) for item in value]
    return value


class Gym:
    def __init__(self, stack, config, seed, run_id, csm_database_dir=None, inputs=NATIVE_INPUTS):
        self.name = config["mcp_server_name"]
        address = urlsplit(config["mcp_server_url"])
        if address.scheme != "http" or address.hostname not in {"localhost", "127.0.0.1"} or not address.port:
            raise ValueError("Hybrid replay is restricted to loopback gyms")
        self.client = stack.enter_context(httpx.Client(base_url=f"http://127.0.0.1:{address.port}", timeout=30, trust_env=False))
        self.database_id = f"hybrid-{run_id}"
        self.csm_database_dir = csm_database_dir
        self.seed = seed["path"]
        blob = (inputs / self.seed).read_bytes()
        if hashlib.sha256(blob).hexdigest() != seed["sha256"]:
            raise ValueError(f"Seed digest mismatch for {self.name}")
        self.headers = {"Accept": "application/json, text/event-stream", "x-database-id": self.database_id}
        self.headers.update({(key if key.lower().startswith("x-") else f"x-{key.lower().replace('_', '-')}"): str(value)
                             for key, value in config["context"].items()})
        self.sequence = 0
        result = self.post("/api/seed-database", {"database_id": self.database_id, "name": self.database_id,
                                                  "sql_content": blob.decode("utf-8-sig")}).json()
        if result.get("success") is not True and result.get("status") != "success":
            raise RuntimeError(f"Seed initialization failed for {self.name}")
        self.rpc("initialize", protocolVersion="2024-11-05", capabilities={},
                 clientInfo={"name": "hybrid-reference", "version": "1"})
        self.rpc("notifications/initialized")
        result = self.rpc("tools/list")
        self.tools = {item["name"]: item["inputSchema"] for item in result["tools"]}
        if result.get("nextCursor"):
            raise ValueError("Paginated inventory is not supported")

    def post(self, path, payload):
        response = self.client.post(path, headers=self.headers, json=payload)
        if not response.is_success:
            raise RuntimeError(f"{self.name} {path}: HTTP {response.status_code}")
        return response

    def rpc(self, method, **params):
        self.sequence += 1
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if not method.startswith("notifications/"):
            payload["id"] = self.sequence
        response = self.post("/mcp", payload)
        if response.headers.get("mcp-session-id"):
            self.headers["mcp-session-id"] = response.headers["mcp-session-id"]
        if "text/event-stream" in response.headers.get("content-type", ""):
            messages = [json.loads(line.removeprefix("data:").strip()) for line in response.text.splitlines() if line.startswith("data:")]
            envelope, = [message for message in messages if message.get("id") == self.sequence]
        else:
            envelope = response.json() if response.content else {}
        if "error" in envelope:
            raise RuntimeError(f"{self.name} {method}: JSON-RPC error {envelope['error'].get('code')}")
        return envelope.get("result")

    def read(self, query):
        if not query.lstrip().upper().startswith(("SELECT ", "WITH ")):
            raise ValueError("Only official read queries and state audits are supported")
        result = self.post("/api/sql-runner", {"database_id": self.database_id, "query": query}).json()
        if result.get("success") is False:
            raise RuntimeError(f"{self.name}: SQL audit failed")
        rows = result.get("data", result.get("rows"))
        if not isinstance(rows, list):
            raise ValueError(f"{self.name}: unexpected SQL response format")
        return rows

    def snapshot(self):
        if self.name == CSM and self.csm_database_dir is not None:
            database = self.csm_database_dir.resolve() / f"csm_{self.database_id}.sqlite"
            with sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True) as connection:
                return sqlite_snapshot(connection)
        if self.name == DRIVE:
            response = self.client.get("/api/download-db-file", headers=self.headers)
            response.raise_for_status()
            with sqlite3.connect(":memory:") as connection:
                connection.deserialize(response.content)
                connection.execute("PRAGMA query_only=ON")
                return sqlite_snapshot(connection)
        tables = self.read("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
        if not tables:
            raise RuntimeError(f"{self.name}: state audit returned no tables")
        snapshot = {}
        for row in tables:
            name = row["name"]
            rows = self.read('SELECT * FROM "' + name.replace('"', '""') + '"')
            count, = self.read('SELECT COUNT(*) AS total FROM "' + name.replace('"', '""') + '"')
            if count["total"] != len(rows):
                raise RuntimeError(f"{self.name}: truncated state audit for {name}")
            snapshot[name] = table_digest(rows)
        return snapshot


def sqlite_snapshot(connection):
    tables = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {name: table_digest(connection.execute('SELECT * FROM "' + name.replace('"', '""') + '"').fetchall())
            for name, in tables}


def table_digest(rows):
    records = sorted(json.dumps(record, sort_keys=True, separators=(",", ":"), default=str) for record in rows)
    return {"rows": len(rows), "sha256": hashlib.sha256("\n".join(records).encode()).hexdigest()}


class Replay:
    def __init__(self, stack, task, scope, csm_database_dir=None, inputs=NATIVE_INPUTS):
        self.task = task
        run_id = uuid4().hex[:12]
        self.gyms = {}
        self.calls = []
        for config in task["gym_servers_config"]:
            gym = Gym(stack, config, scope["archived_seeds"][config["seed_database_file"]], run_id, csm_database_dir, inputs)
            if gym.name in self.gyms:
                raise ValueError(f"Duplicate gym name: {gym.name}")
            self.gyms[gym.name] = gym
        self.routes = {name: sorted(gym.name for gym in self.gyms.values() if name in gym.tools)
                       for name in set(task["selected_tools"]) - set(task["restricted_tools"])}
        if missing := [name for name, gyms in self.routes.items() if not gyms]:
            raise ValueError(f"Native inventory lacks Oracle tools: {sorted(missing)}")

    def call(self, gym, name, /, **arguments):
        if gym not in self.routes.get(name, ()):
            raise ValueError(f"Tool outside selected inventory for {gym}: {name}")
        result = self.gyms[gym].rpc("tools/call", name=name, arguments=arguments)
        content = result.get("structuredContent")
        if content is None:
            text = [item["text"] for item in result.get("content", []) if item.get("type") == "text"]
            try:
                content = json.loads(text[0]) if len(text) == 1 else None
            except json.JSONDecodeError:
                content = None
        failed = result.get("isError", False) or content is None or (isinstance(content, dict) and content.get("success") is False)
        self.calls.append({"gym": gym, "function": name, "args": scrub(arguments), "result": scrub(content) if not failed else None,
                           "is_error": bool(failed)})
        if failed:
            raise RuntimeError(f"Native tool failed: {gym}/{name}")
        return content

    def verify(self):
        comparisons = {"equals": operator.eq, "greater_than": operator.gt, "less_than": operator.lt,
                       "contains": lambda actual, expected: expected in str(actual)}
        checks = []
        for verifier in self.task["verifiers"]:
            gym = verifier["gym_name"]
            config = verifier["validation_config"]
            if verifier["verifier_type"] != "database_state":
                raise ValueError(f"Unsupported verifier type: {verifier['verifier_type']}")
            expected = config["expected_value"]
            try:
                actual = self.gyms[gym].read(config["query"])
                if len(actual) == 1:
                    actual = actual[0]
                    if len(actual) == 1:
                        actual = next(iter(actual.values())) if isinstance(actual, dict) else actual[0]
                passed = comparisons[config.get("comparison_type", "equals")](actual, expected)
                checks.append({"gym": gym, "name": verifier["name"], "expected": expected, "actual": scrub(actual), "passed": passed})
            except (KeyError, RuntimeError, ValueError, TypeError) as error:
                checks.append({"gym": gym, "name": verifier["name"], "passed": False, "error": str(error)})
        return checks

    def snapshot(self):
        return {name: gym.snapshot() for name, gym in self.gyms.items()}


def state_diff(before, after):
    return {gym: {name: {"before": initial.get(name), "after": final.get(name)}
                  for name in sorted(initial.keys() | final.keys()) if initial.get(name) != final.get(name)}
            for gym, initial in before.items() for final in (after[gym],)}


def provision(replay):
    cloud = replay.task["task_id"] == CLOUD
    owner = replay.call(ITSM, "get_user_using_email", email="joanne.simpson@servicenow.com")
    if owner["email"] != "joanne.simpson@servicenow.com" or not owner["active"]:
        raise RuntimeError("Owner lookup did not verify the active requested user")
    if cloud:
        group = replay.call(ITSM, "add_new_user_group", name="Cloud_Ops_Alpha", type="IT Support", manager_id=owner["user_id"])
        replay.call(ITSM, "add_new_group_member", group_id=group["group_id"], user_id=owner["user_id"])
    else:
        location = replay.call(ITSM, "find_location_by_given_name", name="NYC Sales Office")
        item = replay.call(ITSM, "register_configuration_item", name="AI_Compute_Node_01",
                           owner_id=owner["user_id"], location_id=location["location_id"],
                           serial_number="AI-SRV-2025-X99", status="in_stock", cost=15000)
    folder = replay.call(DRIVE, "create_file", name="Cloud_Ops_Shared" if cloud else "Asset_Docs_AI_Node",
                         mimeType="application/vnd.google-apps.folder")["data"]
    document = replay.call(DRIVE, "create_file", name="Charter.txt" if cloud else "Setup_Guide.txt",
                           mimeType="text/plain", parents=[folder["id"]])["data"]
    if not cloud:
        replay.call(DRIVE, "update_files", fileId=document["id"], description="Standard Operating Procedure")
    replay.call(DRIVE, "create_comments", fileId=document["id"],
                content="Charter draft initialized" if cloud else "Asset provisioning started")
    if cloud:
        replay.call(ITSM, "update_user_group", group_id=group["group_id"], description="Shared Drive: Cloud_Ops_Shared")
    else:
        replay.call(ITSM, "update_configuration_item", configuration_item_id=item["configuration_item_id"],
                    name="AI_Compute_Node_01 [Docs Linked]")

    if cloud:
        check, = replay.gyms[DRIVE].read("SELECT COUNT(*) AS total FROM comments c JOIN files f ON f.id=c.file_id "
                                       "WHERE c.content='Charter draft initialized' AND f.name='Charter.txt'")
        if check["total"] != 1:
            raise RuntimeError("Required charter comment not persisted")


def onboard_partner(replay):
    name = "NovaTech Solutions"
    email = "alex.morgan@novatech.com"
    group_name = "NovaTech Tier-2 Support"
    for tool, filters in (("find_account", {"name": name}), ("find_user_by_email", {"email": email}),
                          ("find_user_group", {"name": group_name})):
        if replay.call(CSM, tool, **filters) != {}:
            raise RuntimeError("Expected the native lookup to find no existing onboarding record")
    account = replay.call(CSM, "create_new_account", name=name, account_type="customer", email_domain="novatech.com", active=True)
    user = replay.call(CSM, "add_new_user", first_name="Alex", last_name="Morgan", email=email, role="agent", active=True)
    group = replay.call(CSM, "add_new_user_group", name=group_name, type="support", active=True)
    replay.call(CSM, "add_new_group_member", group_id=group["group_id"], user_id=user["user_id"])
    replay.call(CSM, "update_user_group", group_id=group["group_id"], type="backoffice", active=True)
    replay.call(CSM, "create_contact", account_id=account["account_id"], portal_user_id=user["user_id"], active=True, is_primary=True)
    drive_name = "NovaTech Workspace"
    drive_listing = replay.call(DRIVE, "list_drives", q=f"name = '{drive_name}'")["data"]
    matches = [drive for drive in drive_listing.get("drives", []) if drive["name"] == drive_name]
    if len(matches) > 1 or drive_listing.get("nextPageToken"):
        raise RuntimeError("Shared drive lookup is not unique and complete")
    drive = matches[0] if matches else replay.call(DRIVE, "create_drive", requestId=uuid4().hex, name=drive_name)["data"]
    replay.call(DRIVE, "update_drives", driveId=drive["id"], colorRgb="#1976D2")
    replay.call(DRIVE, "update_drives", driveId=drive["id"], themeId="ocean")
    for name in ("Support_Playbook.txt", "Escalation_Process.txt", "Onboarding_Notes.txt"):
        document = replay.call(DRIVE, "create_file", name=name, mimeType="text/plain", parents=[drive["id"]], supportsAllDrives=True)["data"]
        replay.call(DRIVE, "create_comments", fileId=document["id"], content="Tier-2 support documentation initialized.")


def schedule_warranty_discussion(replay):
    installed = replay.call(CSM, "find_installed_product_by_serial", serial_number="P55-940931-6065")
    if date.fromisoformat(installed["warranty_end"]) <= date(2025, 12, 31):
        return
    product = replay.call(CSM, "find_product_by_id", product_id=str(installed["product_id"]))
    settings = replay.call(CALENDAR, "list_settings")["items"]
    timezone, = [setting["value"] for setting in settings if setting["id"].endswith("timezone")]
    calendars = replay.call(CALENDAR, "get_calendar_list")
    if calendars.get("nextPageToken"):
        raise RuntimeError("Calendar lookup is incomplete")
    calendar, = [entry for entry in calendars["items"] if entry["summary"] == "Sales Activities"
                 and entry["accessRole"] == "owner" and not entry.get("deleted")]
    start = datetime(2026, 1, 25, 10, tzinfo=ZoneInfo(timezone))
    end = start + timedelta(hours=1)
    replay.call(CSM, "register_new_interaction", account_id=str(installed["account_id"]),
                channel="email", status="open", started_at="2025-12-20 10:00:00")
    replay.call(CALENDAR, "create_event", calendarId=calendar["id"], summary="Warranty Discussion",
                description=product["name"], start={"dateTime": start.isoformat(), "timeZone": timezone},
                end={"dateTime": end.isoformat(), "timeZone": timezone})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task_id")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--recipe", type=Path, help="JSON list of explicit gym/function/args reference calls")
    parser.add_argument("--baseline", action="store_true", help="Run a built-in native reference")
    parser.add_argument("--inputs", type=Path, default=NATIVE_INPUTS, help="Local catalog output with original tasks and SQL seeds")
    parser.add_argument("--csm-database-dir", type=Path, help="Read-only CSM database directory for complete state audits")
    args = parser.parse_args()
    scope = json.loads((ROOT / "scope.json").read_text())
    tasks_file = args.inputs / "tasks.jsonl"
    if not tasks_file.is_file():
        parser.error("Native tasks are missing. Generate local inputs using catalog.py and pass --inputs.")
    with tasks_file.open(encoding="utf-8") as stream:
        tasks = {task["task_id"]: task for task in map(json.loads, stream)}
    task = tasks[args.task_id]
    references = {ASSET: provision, CLOUD: provision, NOVA: onboard_partner, WARRANTY: schedule_warranty_discussion}
    if args.baseline and (args.recipe or args.task_id not in references):
        parser.error("No built-in reference for this task, or conflicting recipe")
    execute = args.recipe or args.baseline
    record = {"task_id": args.task_id, "execution_mode": "native_mcp_reference" if execute else "native_preflight",
              "policy_audit": "not_adjudicated"}
    with ExitStack() as stack:
        try:
            replay = Replay(stack, task, scope, args.csm_database_dir, args.inputs)
            record["services"] = {name: {"database_id": gym.database_id, "seed": gym.seed, "native_tools": len(gym.tools)}
                                  for name, gym in replay.gyms.items()}
            record["oracle_schemas"] = {tool: {name: replay.gyms[name].tools[tool] for name in gyms}
                                        for tool, gyms in sorted(replay.routes.items())}
            error = None
            if execute:
                before = replay.snapshot()
                try:
                    if args.baseline:
                        references[args.task_id](replay)
                    else:
                        for call in json.loads(args.recipe.read_text()):
                            replay.call(call["gym"], call["function"], **call["args"])
                except (KeyError, RuntimeError, ValueError, httpx.HTTPError) as exc:
                    error = str(exc)
                finally:
                    record["calls"] = replay.calls
                    record["state_audit"] = state_diff(before, replay.snapshot())
            checks = record["verification"] = replay.verify()
            record["status"] = ("passed" if not error and checks and all(check["passed"] for check in checks) else "failed") if execute else "preflight_only"
            if error:
                record["error"] = error
        except (KeyError, OSError, RuntimeError, ValueError, sqlite3.Error, httpx.HTTPError) as error:
            record.update(status="failed" if execute else "preflight_blocked", error=str(error))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(record["status"])
    return 1 if record["status"] in {"failed", "preflight_blocked"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
