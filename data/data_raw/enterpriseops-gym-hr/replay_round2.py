import argparse
import json
import sqlite3
from pathlib import Path
from uuid import uuid4

import httpx


ROOT = Path(__file__).resolve().parent
NATIVE_INPUTS = ROOT / ".native-inputs"
DANIEL = "task_20251224_133749_739_c4ad7a70_9df76270"
SAMANTHA = "task_20260115_130330_068_00364ece_cf2e9cf1"


class Replay:
    def __init__(self, task, database_dir, phase, inputs=NATIVE_INPUTS):
        config, = task["gym_servers_config"]
        self.phase = phase
        self.database_id = f"hr-r2-{uuid4().hex[:12]}"
        self.database = database_dir / f"hr_{self.database_id}.sqlite"
        self.seed = inputs / "seeds" / Path(config["seed_database_file"]).name
        self.task = task
        self.client = httpx.Client(base_url="http://127.0.0.1:8008", trust_env=False, timeout=30)
        self.headers = {"Accept": "application/json, text/event-stream", **config["context"],
                        "x-database-id": self.database_id}
        self.sequence = 0
        self.calls = []
        response = self.client.post("/api/seed-database", json={"database_id": self.database_id,
                                    "name": self.database_id, "sql_content": self.seed.read_text()})
        response.raise_for_status()
        if not self.database.is_file():
            raise RuntimeError("Seeded database is not available for audit")
        if phase.startswith("branch_"):
            with sqlite3.connect(self.database) as connection:
                connection.execute("""INSERT INTO user (user_id,first_name,last_name,email,role,active,org_id,created_at,updated_at)
                    SELECT 172,first_name,last_name,'david.johnston.alt@example.test',role,active,org_id,created_at,updated_at
                    FROM user WHERE user_id=72""")
                connection.execute("""INSERT INTO hr_profile
                    (hr_profile_id,number,user_id,personal_email,manager,location_type,national_tax_id,position,org_id)
                    SELECT 172,'HRP-R2-0172',172,'david.johnston.alt@example.test',manager,location_type,
                           'R2-TEST-0172',position,org_id FROM hr_profile WHERE hr_profile_id=72""")
        elif phase == "negative":
            with sqlite3.connect(self.database) as connection:
                connection.execute("UPDATE user SET active=0 WHERE user_id=11")
        self.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                "clientInfo": {"name": "hr-reference", "version": "2"}})
        self.rpc("notifications/initialized")
        native = self.rpc("tools/list")["tools"]
        self.tools = {tool["name"]: tool["inputSchema"] for tool in native if tool["name"] in task["selected_tools"]}
        if set(self.tools) != set(task["selected_tools"]):
            raise RuntimeError("Oracle inventory not installed")

    def rpc(self, method, params=None):
        self.sequence += 1
        payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not method.startswith("notifications/"):
            payload["id"] = self.sequence
        response = self.client.post("/mcp", json=payload, headers=self.headers)
        response.raise_for_status()
        if "mcp-session-id" in response.headers:
            self.headers["mcp-session-id"] = response.headers["mcp-session-id"]
        if not response.content:
            return None
        message = response.json()
        if "error" in message:
            raise RuntimeError(f"MCP protocol failure in {method}")
        return message["result"]

    def call(self, name, projection, /, **args):
        if name not in self.tools:
            raise ValueError(f"Non-Oracle tool: {name}")
        wire = self.rpc("tools/call", {"name": name, "arguments": args})
        result = json.loads(wire["content"][0]["text"])
        if wire.get("isError") or result.get("success") is False or "error" in result:
            raise RuntimeError(f"Tool rejected {name}: {result.get('message', result.get('error', 'unknown'))}")
        self.calls.append({"function": name, "args": args, "result": projection(result)})
        return result

    def query(self, query, parameters=()):
        with sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True) as connection:
            return connection.execute(query, parameters).fetchall()

    def verifiers(self):
        checks = []
        for verifier in self.task["verifiers"]:
            config = verifier["validation_config"]
            ((actual,),) = self.query(config["query"])
            expected = config["expected_value"]
            kind = config["comparison_type"]
            passed = {"equals": lambda: actual == expected, "greater_than": lambda: actual > expected}[kind]()
            checks.append({"name": verifier["name"], "actual": actual, "expected": expected,
                           "comparison_type": kind, "passed": passed})
        return checks


def entity(key, *fields):
    return lambda result: {name: result[key][name] for name in fields}


def ack(result):
    return {"success": result["success"]}


def daniel(replay):
    users = {}
    for first, last in [("Daniel", "Clark"), ("Travis", "Wood")]:
        users[first] = replay.call("get_user_using_name", entity("user", "user_id", "email", "active"),
                                   first_name=first, last_name=last)["user"]
    replay.call("get_hr_service_by_name", ack, service_name="Employee Profile Update")
    replay.call("find_group_by_name", ack, name="HR Service Desk")
    members = replay.call("list_group_members", lambda result: {"user_ids": [
        member["user_id"] for member in result["user_group_memberships"]]}, group_id=4)
    if replay.phase == "negative":
        return {"assignee_active": users["Travis"]["active"], "case_created": False}
    assert users["Travis"]["active"]
    if not any(member["user_id"] == 11 for member in members["user_group_memberships"]):
        replay.call("add_new_group_member", ack, group_id="4", user_id="11")
    created = replay.call("create_new_hr_case", lambda result: {"hr_case_id": result["hr_case_id"]},
                status="work_in_progress", hr_service="35", opened_for="Daniel Clark",
                priority="moderate", source="phone", assigned_to="Travis Wood", assignment_group="HR Service Desk",
                short_description="Service: Employee Profile Update, Subject: Daniel Clark, Detail: profile information update",
                coe_type="Workforce Administration", account_number="NA")
    case_id = created["hr_case_id"]
    for person in users.values():
        replay.call("send_notification", ack, hr_case_id=case_id, email=person["email"], type="update",
                    status="work_in_progress")
    return {"case_id": case_id, "assignee_active": True, "group_membership_before_assignment": True}


def samantha(replay):
    candidates = replay.call("list_users", lambda result: {"users": [
        {field: user[field] for field in ("user_id", "first_name", "last_name", "active", "role")}
        for user in result["users"]]}, first_name_like="David", last_name_like="Johnston", active=True)
    manager_ids = sorted(user["user_id"] for user in candidates["users"] if user["role"] == "manager")
    assert manager_ids == ([72, 172] if replay.phase.startswith("branch_") else [72])
    if replay.phase == "branch_b":
        manager = 172
    else:
        manager = 72
    replay.call("update_hr_profile", ack, user_id="12", manager=str(manager), location_type="Remote")
    ((recorded,),) = replay.query("SELECT manager FROM hr_profile WHERE hr_profile_id=12")
    assert recorded == manager
    direct_reports = {key: replay.query("SELECT count(*) FROM hr_profile WHERE manager=? AND user_id<>12", (key,))[0][0]
                      for key in manager_ids}
    return {"observable_manager_candidates": manager_ids, "manager_written": recorded, "other_direct_reports": direct_reports,
            "scope": "manager_write_probe_only"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task", choices=("daniel", "samantha"))
    parser.add_argument("--database-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--inputs", type=Path, default=NATIVE_INPUTS)
    args = parser.parse_args()
    task_id = {"daniel": DANIEL, "samantha": SAMANTHA}[args.task]
    tasks = (json.loads(line) for line in (args.inputs / "tasks.jsonl").read_text().splitlines())
    task = next(task for task in tasks if task["task_id"] == task_id)
    phases = ("baseline", "negative", "recovery") if args.task == "daniel" else ("control", "branch_a", "branch_b")
    args.output.mkdir(parents=True, exist_ok=True)
    for phase in phases:
        replay = Replay(task, args.database_dir.resolve(), phase, args.inputs)
        try:
            audit = {"daniel": daniel, "samantha": samantha}[args.task](replay)
            checks = replay.verifiers() if args.task == "daniel" else []
            passed = (all(check["passed"] for check in checks) if phase in {"baseline", "recovery"}
                      else not audit["assignee_active"] if phase == "negative" else True)
            record = {"task_id": task_id, "execution_mode": "native_mcp_reference", "phase": phase,
                      "status": "passed" if passed else "failed", "database_id": replay.database_id,
                      "database_seed": f"seeds/{replay.seed.name}", "calls": replay.calls,
                      "verification": checks, "state_audit": audit}
            path = args.output / f"{task_id}-{phase}.json"
            path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(phase, record["status"], sum(check["passed"] for check in checks), len(checks))
        finally:
            replay.client.close()


if __name__ == "__main__":
    main()
