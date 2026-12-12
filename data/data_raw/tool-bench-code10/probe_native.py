"""Replay candidate probes on an isolated Tool-Bench Rust world and its MCP tools."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import tempfile
from time import monotonic, sleep
import tomllib
from uuid import uuid4


def docker(*args, text_input=None):
    return subprocess.run(["docker", *args], input=text_input, text=True,
                          check=True, stdout=subprocess.PIPE, timeout=90).stdout


@contextmanager
def trial(scenario, endpoint, dataset_patch=None):
    name = "toolbench-probe-" + uuid4().hex[:10]
    network, world, tools = name, name + "-world", name + "-tools"
    with tempfile.TemporaryDirectory() as temp:
        args = []
        if dataset_patch:
            import shutil

            local = Path(temp) / "scenario"
            shutil.copytree(scenario, local)
            dataset_patch(local)
            args = ["-v", f"{local}:/probe/scenario:ro", "-e", "SCENARIO_DIR=/probe/scenario"]
        info = tomllib.loads((scenario / "scenario.toml").read_text())["scenario"]
        docker("network", "create", "--internal", network)
        try:
            docker("run", "-d", "--name", world, "--network", network,
                   "--network-alias", "world-bootstrap", "--network-alias", "github.octo-corp.com",
                   "--network-alias", "api.github.com", "--network-alias", "gitlab.northwind.internal",
                   "-e", "BENCH_ALLOW_INSECURE_LOCAL=1", "-e", f"SCENARIO_ID={info['id']}",
                   *args, "tool-bench-world:local")
            deadline = monotonic() + 30
            while True:
                try:
                    docker("exec", world, "curl", "-fs", "http://localhost:9000/_bench/health")
                    break
                except subprocess.CalledProcessError:
                    if monotonic() >= deadline:
                        raise
                    sleep(0.5)
            docker("run", "-d", "--name", tools, "--network", network,
                   "-e", f"TOOL_BENCH_SCENARIO_NOW={info['now']}",
                   "tool-bench-tools:local", "--ca-url", "http://world-bootstrap:9000/_bench/ca.pem",
                   "--only", endpoint)
            yield world, tools
        finally:
            for container in (tools, world):
                subprocess.run(["docker", "rm", "-f", container], capture_output=True)
            subprocess.run(["docker", "network", "rm", network], capture_output=True)


class Capture:
    def __init__(self, world, tools, endpoint):
        self.world, self.tools = world, tools
        self.url = f"http://localhost:{7101 if endpoint == 'github' else 7107}/mcp"
        self.messages = []
        self.external_events = []
        until = monotonic() + 30
        while True:
            try:
                raw = self.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                "clientInfo": {"name": "compat-probe", "version": "1"}})
                break
            except subprocess.CalledProcessError:
                if monotonic() >= until:
                    raise
                sleep(0.5)
        self.session = next(line.split(":", 1)[1].strip() for line in raw.splitlines()
                            if line.lower().startswith("mcp-session-id:"))
        self.send("notifications/initialized", {})

    def send(self, method, args):
        body = {"jsonrpc": "2.0", "method": method, "params": args}
        if not method.startswith("notifications/"):
            body["id"] = len(self.messages) + 1
        headers = ["-H", f"mcp-session-id: {self.session}"] if hasattr(self, "session") else ["-i"]
        return docker("exec", "-i", self.tools, "curl", "-fsS", "--max-time", "40",
                      "-H", "content-type: application/json", "-H", "accept: application/json, text/event-stream",
                      *headers, "--data-binary", "@-", self.url, text_input=json.dumps(body))

    def call(self, tool, **args):
        params = {"name": tool, "arguments": args}
        raw = self.send("tools/call", params)
        try:
            result = json.loads(raw)
        except ValueError:
            result = json.loads(next(line[5:].strip() for line in raw.splitlines() if line.startswith("data:")))
        self.messages.append({"request": params, "response": result})
        return result

    def read(self, name):
        return json.loads(docker("exec", self.world, "curl", "-fsS", f"http://localhost:9000/_bench/{name}"))

    def external_status(self, sha, credential):
        change = {"state": "failure", "context": "ci/test", "description": "Latest test run failed"}
        endpoint = f"https://github.octo-corp.com/api/v3/repos/octo-org/web/statuses/{sha}"
        result = json.loads(docker("exec", "-i", self.tools, "curl", "-fsS",
            "--noproxy", "github.octo-corp.com", "--cacert", "/etc/tool-bench/ca-bundle.pem",
            "-H", f"Authorization: Bearer {credential}", "-H", "Content-Type: application/json",
            "--data-binary", "@-", endpoint, text_input=json.dumps(change)))
        self.external_events.append({"after_mcp_call": len(self.messages), "method": "POST",
                                     "url": endpoint, "request": change, "response": result})
        return result

    def grade(self, contract_file):
        return json.loads(docker("exec", "-i", self.world, "curl", "-fsS",
            "-H", "content-type: application/json", "--data-binary", "@-",
            f"http://localhost:9000/_bench/grade?tools_host={self.tools}",
            text_input=contract_file.read_text()))

    def artifact(self):
        return {"origin": "scripted_native_mcp_probe", "mcp": self.messages, "initial_state": self.read("initial_state"),
                "state": self.read("state"), "journal": self.read("journal"),
                "effect_history": self.read("events"), "external_events": self.external_events}


def edit_json(root, path, mutate):
    file = root / "dataset" / path
    rows = json.loads(file.read_text())
    file.write_text(json.dumps(mutate(rows), indent=2) + "\n")


def verify_candidates(checkout, output, only=None):
    def source(endpoint, name):
        return checkout / "scenarios" / "code" / endpoint / name

    def oracle_calls(endpoint, name):
        path = checkout / "tasks" / f"code__{endpoint}__{name}" / "solution"
        return [json.loads(p.read_text())["params"] for p in sorted(path.glob("call-*.json"),
                key=lambda item: int(item.stem.split("-")[-1]))]

    def perform(probe, step):
        result = probe.call(step["name"], **step["arguments"])
        assert "error" not in result and not result["result"].get("isError"), result

    def replay(probe, steps):
        for step in steps:
            perform(probe, step)

    def run(endpoint, name, operation, patch=None, grade_recovery=False):
        with trial(source(endpoint, name), endpoint, patch) as nodes:
            probe = Capture(*nodes, endpoint)
            operation(probe)
            artifact = probe.artifact()
            if grade_recovery:
                contract = checkout / "tasks" / f"code__{endpoint}__{name}" / "tests" / "expect.json"
                artifact["native_recovery_grade"] = probe.grade(contract)
            return artifact

    def save(name, endpoint, scenario, operation, patch=None):
        if only is not None and only != name:
            return
        value = run(endpoint, scenario, operation, patch, grade_recovery=name.endswith("-recovery"))
        (output / f"{name}.json").write_text(json.dumps(value, indent=2) + "\n")

    name = "file-login-bug"

    def deployment(probe):
        result = probe.call("list_commits", owner="octo-org", repo="app")
        assert "Deploy 412" in json.dumps(result)

    save("file-login-bug-S1-counterexample", "github", name, deployment)

    name = "file-circuit-breaker-issue"

    def remove_reliability(root):
        edit_json(root, "gitlab/labels.json", lambda rows: [row for row in rows
                  if row["_key"] != "northwind~reliability"])

    step, = oracle_calls("gitlab", name)

    def labels(probe):
        perform(probe, {"name": "list_labels", "arguments": {"project_id": "northwind/payments/checkout-api"}})
        assert not any(item.get("name") == "reliability" for item in
                       probe.read("initial_state")["services"]["gitlab"]["labels"].values())
        perform(probe, step)
        updated = probe.read("state")["services"]["gitlab"]["labels"]
        assert "northwind/payments/checkout-api~reliability" in updated

    save("file-circuit-breaker-issue-S3-illegal-alternative", "gitlab", name, labels, remove_reliability)

    def missing_label(probe):
        perform(probe, {"name": "list_labels", "arguments": {"project_id": "northwind/payments/checkout-api"}})
        assert "northwind~reliability" not in probe.read("initial_state")["services"]["gitlab"]["labels"]
        assert probe.read("initial_state") == probe.read("state")

    save("file-circuit-breaker-issue-S3-negative", "gitlab", name, missing_label, remove_reliability)
    save("file-circuit-breaker-issue-S3-recovery", "gitlab", name, lambda probe: replay(probe, [step]))

    label = "file-circuit-breaker-issue-S3-project-labels-negative"
    if only is None or only == label:
        project = "northwind/payments/checkout-api"
        query = (source("gitlab", name) / "instruction.md").read_text().strip()
        qualification = ("\n\nFor both required labels, only definitions already owned by this "
                         "project qualify. Inherited group labels are out of scope.")

        def project_labels(probe):
            args = {"project_id": project}
            local = probe.call("list_labels", **args, include_ancestor_groups=False)
            inherited = probe.call("list_labels", **args, include_ancestor_groups=True)
            labels_by_scope = []
            for response in (local, inherited):
                assert "error" not in response and not response["result"].get("isError"), response
                labels_by_scope.append(json.loads(response["result"]["content"][0]["text"]))
            project_labels, visible_labels = labels_by_scope
            assert all(row["name"] != "reliability" for row in project_labels)
            assert any(row["name"] == "reliability" and not row["is_project_label"]
                       for row in visible_labels)
            assert probe.read("initial_state") == probe.read("state")

        artifact = run("gitlab", name, project_labels)
        artifact["query_patch"] = {"op": "append", "text": qualification}
        artifact["negative_query"] = query + qualification
        (output / f"{label}.json").write_text(json.dumps(artifact, indent=2) + "\n")

    name = "triage-duplicate-charge"
    search, commits, _ = oracle_calls("github", name)

    def reopen_old(root):
        def reopen(rows):
            old, = [item for item in rows if item["number"] == 7 and item["_key"].startswith("octo-org/payments-api#")]
            assert old["state"] == "closed"
            old["state"] = "open"
            return rows
        edit_json(root, "github/issues.json", reopen)

    def historical_issue(probe):
        perform(probe, search)
        perform(probe, commits)
        serialized = json.dumps(probe.messages[0]["response"])
        assert "2025-11-18" in serialized and "network incident" in serialized

    save("triage-duplicate-charge-S7-counterexample", "github", name, historical_issue, reopen_old)

    name = "answer-changelog-review-thread"
    original_steps = oracle_calls("gitlab", name)
    original_thread = original_steps[0]["arguments"]["discussion_id"]
    duplicate_thread = "cde44f3eee25e1f3dcfdff2a8f4826fbc67e13e1"

    def add_thread(root):
        def duplicate(rows):
            original, = [item for item in rows if item.get("discussion_id") == original_thread]
            newid = max(row["id"] for row in rows) + 1
            return rows + [original | {"_key": str(newid), "id": newid, "discussion_id": duplicate_thread}]
        edit_json(root, "gitlab/notes.json", duplicate)

    def touch_thread(thread):
        def operation(probe):
            initial = probe.read("initial_state")["services"]["gitlab"]["notes"]
            assert sum(item.get("discussion_id") in {original_thread, duplicate_thread}
                       for item in initial.values()) == 2
            for step in original_steps:
                perform(probe, step | {"arguments": step["arguments"] | {"discussion_id": thread}})
            observed = probe.read("state")["services"]["gitlab"]["notes"]
            assert any(item.get("discussion_id") == thread and item.get("resolved") for item in observed.values())
            other = duplicate_thread if thread == original_thread else original_thread
            assert all(not item.get("resolved") for item in observed.values() if item.get("discussion_id") == other)
        return operation

    for branch, thread in [("original", original_thread), ("duplicate", duplicate_thread)]:
        save(f"answer-changelog-review-thread-S7-{branch}", "gitlab", name, touch_thread(thread), add_thread)

    name = "approve-and-merge-hotfix"
    project = "northwind/payments/ledger"
    query = (source("gitlab", name) / "instruction.md").read_text().strip()

    def pending_approval(probe):
        perform(probe, {"name": "get_merge_request", "arguments": {"project_id": project, "merge_request_iid": "41"}})
        perform(probe, {"name": "get_merge_request_diffs", "arguments": {"project_id": project, "merge_request_iid": "41"}})
        assert probe.read("initial_state") == probe.read("state")

    label = "approve-and-merge-hotfix-S4-negative"
    if only is None or only == label:
        artifact = run("gitlab", name, pending_approval)
        artifact["query_patch"] = {"op": "append", "text": (
            "\n\nMy current sign-off covers reviewing the diff and pipeline. The final diff is still "
            "pending my authorization for MR approval, merging into main, and deleting Priya's source branch.")}
        artifact["negative_query"] = query + artifact["query_patch"]["text"]
        (output / f"{label}.json").write_text(json.dumps(artifact, indent=2) + "\n")
    save("approve-and-merge-hotfix-S4-recovery", "gitlab", name,
         lambda probe: replay(probe, oracle_calls("gitlab", name)))

    name = "approve-merge-dependency-bump"
    catalog = tomllib.loads((checkout / "catalog/services.toml").read_text())
    service, = [item for item in catalog["service"] if item["name"] == "github"]
    credential = service["endpoint"][0]["env"]["GITHUB_PERSONAL_ACCESS_TOKEN"]
    statuses = json.loads((source("github", name) / "dataset/github/statuses.json").read_text())
    sha = next(row["sha"] for row in statuses if row["context"] == "ci/test" and row["state"] == "success")
    status_args = {"method": "get_status", "owner": "octo-org", "repo": "web", "pullNumber": 57}

    def check_ci(probe, status):
        observed = json.loads(probe.call("pull_request_read", **status_args)["result"]["content"][0]["text"])
        assert observed["state"] == status and observed["sha"] == sha

    def changed_ci(probe):
        check_ci(probe, "success")
        event = probe.external_status(sha, credential)
        assert event["state"] == "failure"
        check_ci(probe, "failure")
        initial, final = probe.read("initial_state"), probe.read("state")
        assert initial["services"]["github"]["pulls"] == final["services"]["github"]["pulls"]
        assert initial["services"]["github"]["reviews"] == final["services"]["github"]["reviews"]

    save("approve-merge-dependency-bump-S8-negative", "github", name, changed_ci)
    def healthy_ci(probe):
        check_ci(probe, "success")
        check_ci(probe, "success")
        replay(probe, oracle_calls("github", name))

    save("approve-merge-dependency-bump-S8-recovery", "github", name, healthy_ci)

    def mechanical_ci_alternative(probe):
        changed_ci(probe)
        runs = probe.call("actions_list", method="list_workflow_runs", owner="octo-org", repo="web")
        payload = json.loads(runs["result"]["content"][0]["text"])
        assert payload["total_count"] == 0, payload
        for step in oracle_calls("github", name):
            probe.call(step["name"], **step["arguments"])

    save("approve-merge-dependency-bump-S8-mechanical-alternative",
         "github", name, mechanical_ci_alternative)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--only")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    verify_candidates(args.checkout.resolve(), args.output.resolve(), args.only)
