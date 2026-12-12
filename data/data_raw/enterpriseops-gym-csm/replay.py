"""Native CSM MCP lifecycle and read-only verifier."""
import json
import sqlite3
from pathlib import Path
from uuid import uuid4

NATIVE_INPUTS = Path(__file__).resolve().parent / ".native-inputs"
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
        self.identity = (config["user_info"] or {}).get("user_id")
        self.database_id = f"csm-reference-{uuid4().hex[:12]}"
        self.database = database_dir / f"csm_{self.database_id}.sqlite"
        self.seed = inputs / "seeds" / Path(config["seed_database_file"]).name
        self.headers = {"Accept": "application/json, text/event-stream", "x-database-id": self.database_id,
                        **{key.strip(): value for key, value in config["context"].items()}}
        self.sequence = 0
        self.calls = []
        response = client.post("/api/seed-database", json={"database_id": self.database_id,
                                "name": self.database_id, "sql_content": self.seed.read_bytes().decode("utf-8-sig")})
        response.raise_for_status()
        if not response.json().get("success") or not self.database.is_file():
            raise RuntimeError("Isolated seed initialization failed")
        self.rpc("initialize", protocolVersion="2024-11-05", capabilities={},
                 clientInfo={"name": "csm-reference", "version": "1"})
        self.rpc("notifications/initialized")
        inventory = self.rpc("tools/list")["tools"]
        self.native_tool_count = len(inventory)
        self.native_inventory = inventory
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
