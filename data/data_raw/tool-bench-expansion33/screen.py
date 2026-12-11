"""Screen the pinned Tool-Bench expansion and replay its published controls."""
import argparse
import importlib.util
import json
import os
import re
import subprocess
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from time import monotonic, sleep
import tomllib
from uuid import uuid4

PIN = "285b5896e3487b0e052bda1b606e0ae1863bc4a8"
GROUPS = {
    2: ("business/stripe", "business/shopify", "cloud/okta"),
    3: ("collab/google", "ops/kubernetes", "ops/pagerduty", "code/terraform"),
    4: ("collab/multi/google-refund-damaged-order", "business/multi/zendesk-refund-via-stripe",
        "business/multi/shopify-vip-stripe-coupon", "collab/multi/linear-cloudflare-api-origin-cutover",
        "collab/multi/slack-google-cutover-calendar"),
}
DEPS = Path(os.environ.get("TOOL_BENCH_EXPANSION_DEPS", "/workspace/scratch/tool-bench-expansion")).resolve()
PILOT = Path(__file__).resolve().parents[1] / "tool-bench-code10" / "probe_native.py"
spec = importlib.util.spec_from_file_location("pilot_probe", PILOT)
pilot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pilot)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def scoped(checkout):
    for batch, groups in GROUPS.items():
        for group in groups:
            root = checkout / "scenarios" / group
            sources = [root] if batch == 4 else sorted(p.parent for p in root.glob("*/scenario.toml"))
            if len(sources) != (1 if batch == 4 else 4):
                raise ValueError(f"Unexpected scope size: {group}")
            for source in sources:
                relative = source.relative_to(checkout / "scenarios")
                task = checkout / "tasks" / "__".join(relative.parts)
                oracle = task / "solution"
                steps = [(int(port), json.loads((oracle / filename).read_text()))
                         for port, filename in re.findall(r'^(?:bound_)?call (\d+) "\$DIR/(call-\d+\.json)"',
                                                          (oracle / "solve.sh").read_text(), re.M)]
                assert len(steps) == sum(bool(re.fullmatch(r"call-\d+\.json", p.name)) for p in oracle.glob("call-*.json"))
                yield batch, source, task, steps


class Endpoint(pilot.Capture):
    def __init__(self, world, tools, port):
        self.port = port
        super().__init__(world, tools, "native")

    def send(self, method, args):
        self.url = f"http://localhost:{self.port}/mcp"
        return super().send(method, args)


@contextmanager
def isolated(source, services, image, solution=None, dataset=None):
    name = "toolbench-exp-" + uuid4().hex[:9]
    world, tools = name + "-world", name + "-tools"
    catalog = {s["name"]: s for s in services}
    info = tomllib.loads((source / "scenario.toml").read_text())["scenario"]
    pilot.docker("network", "create", "--internal", name)
    try:
        aliases = ["world", "world-bootstrap"] + [host for s in services for host in s.get("hosts", [])]
        pilot.docker("run", "-d", "--name", world, "--network", name,
                     *[arg for host in aliases for arg in ("--network-alias", host)],
                     "-e", "BENCH_ALLOW_INSECURE_LOCAL=1", "-e", f"SCENARIO_ID={info['id']}",
                     *([] if dataset is None else ["-v", f"{dataset}:/bench-scenario:ro", "-e",
                                                    "SCENARIO_DIR=/bench-scenario"]), "tool-bench-world:local")
        deadline = monotonic() + 30
        while True:
            try:
                pilot.docker("exec", world, "curl", "-fs", "http://localhost:9000/_bench/health")
                break
            except subprocess.CalledProcessError:
                if monotonic() > deadline:
                    raise
                sleep(.5)
        ids = [e["id"] for s in catalog.values() for e in s["endpoint"]]
        no_proxy = ",".join(["localhost", "127.0.0.1", "tools", *aliases])
        pilot.docker("run", "-d", "--name", tools, "--network", name,
                     "-e", f"NO_PROXY={no_proxy}", "-e", f"no_proxy={no_proxy}",
                     "-e", f"TOOL_BENCH_SCENARIO_NOW={info['now']}",
                     "--network-alias", "tools",
                     *([] if solution is None else ["-v", f"{solution}:/bench-oracle:ro"]),
                     "-v", f"{DEPS}/python:/opt/python:ro", "-e", "PYTHONPATH=/opt/python",
                     "-v", f"{DEPS}/npm/node_modules:/opt/npm/node_modules:ro",
                     "-v", f"{DEPS}/bin/terraform-mcp-server:/opt/bin/terraform-mcp-server:ro",
                     "-e", "PATH=/opt/python/bin:/opt/bin:/opt/npm/node_modules/.bin:/usr/local/bin:/usr/bin:/bin",
                     image, "--ca-url", "http://world-bootstrap:9000/_bench/ca.pem", "--only", ",".join(ids))
        yield world, tools
    finally:
        subprocess.run(["docker", "rm", "-f", tools, world], capture_output=True)
        subprocess.run(["docker", "network", "rm", name], capture_output=True)


def grade(world, tools, contract, steps, answer=None, stock_oracle=False):
    sessions = {}
    trace = []
    for port, request in ([] if stock_oracle else steps):
        if port not in sessions:
            sessions[port] = Endpoint(world, tools, port)
        params = request["params"]
        response = sessions[port].call(params["name"], **params["arguments"])
        trace.append({"port": port, "request": request, "response": response})
    stdout = None
    if stock_oracle:
        for port in sorted({port for port, _ in steps}):
            Endpoint(world, tools, port)
        pilot.docker("exec", tools, "mkdir", "-p", "/app")
        stdout = pilot.docker("exec", "-e", "ORACLE_REQUEST_CAPTURE_DIR=/tmp/oracle-requests",
                             tools, "sh", "/bench-oracle/solve.sh")
        captured = pilot.docker("exec", tools, "sh", "-c",
            "find /tmp/oracle-requests -name request.json -printf '%T@ %p\n' | sort -n | cut -d' ' -f2- | xargs jq -s .")
        trace = json.loads(captured)
        if len(trace) != len(steps):
            raise ValueError(f"Expected {len(steps)} Oracle requests, captured {len(trace)}")
    if answer is not None:
        pilot.docker("exec", "-i", world, "curl", "-fsS", "--data-binary", "@-",
                     "http://localhost:9000/_bench/answer", text_input=answer)
    metrics = json.loads(pilot.docker("exec", "-i", world, "curl", "-fsS",
        "-H", "content-type: application/json", "--data-binary", "@-",
        f"http://localhost:9000/_bench/grade?tools_host={tools}", text_input=contract.read_text()))
    evidence = json.loads(pilot.docker("exec", world, "curl", "-fsS",
                                      f"http://localhost:9000/_bench/evidence?tools_host={tools}"))
    return {"source": "upstream_oracle_native_world_grade" if steps else "native_nop_world_grade",
            "metrics": metrics, "mcp": trace, "oracle_stdout": stdout, "evidence": evidence}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--image", default="tool-bench-tools:expansion")
    parser.add_argument("--runtimes", default="replica")
    parser.add_argument("--inventory-only", action="store_true")
    parser.add_argument("--batch", type=int, choices=GROUPS)
    parser.add_argument("--partition", type=int, choices=(0, 1))
    args = parser.parse_args()
    checkout = args.checkout.resolve()
    if subprocess.check_output(["git", "-C", checkout, "rev-parse", "HEAD"], text=True).strip() != PIN:
        raise ValueError("Tool-Bench checkout does not match the pinned revision")
    catalog = tomllib.loads((checkout / "catalog/services.toml").read_text())["service"]
    ports = {e["mcp_port"]: (s, e) for s in catalog for e in s["endpoint"]}
    task_keywords = {p.parent.name: tomllib.loads(p.read_text())["task"]["keywords"]
                     for p in (checkout / "tasks").glob("*/task.toml")}
    kinds = Counter("write" if "write" in keywords else "lookup" for keywords in task_keywords.values())
    assert kinds == {"write": 100, "lookup": 50}
    rows = []
    for index, (batch, source, task, steps) in enumerate(scoped(checkout)):
        pinned = task / "tests" / "expect.json"
        source_rel = str(source.relative_to(checkout))
        row = {"id": task.name, "batch": batch, "scenario": source_rel,
               "contract_sha256": sha256(pinned.read_bytes()).hexdigest(),
               "kind": "write" if "write" in task_keywords[task.name] else "lookup",
               "query": (source / "instruction.md").read_text().strip(),
               "oracle_tools": [x["params"]["name"] for _, x in steps],
               "services": sorted({ports[p][0]["name"] for p, _ in steps}),
               "runtimes": sorted({ports[p][1]["runtime"] for p, _ in steps})}
        rows.append(row)
        for label, oracle, expected in (("oracle", steps, 1), ("nop", [], 0)):
            ref = Path("controls") / task.name / f"{label}.json"
            path = args.output / ref
            selected = (args.batch is None or args.batch == batch) and (
                args.partition is None or index % 2 == args.partition)
            if (not path.exists() and not args.inventory_only and selected
                    and set(row["runtimes"]) <= set(args.runtimes.split(","))):
                answer_file = task / "solution" / "answer.md"
                services = [s for s in catalog if s["name"] in row["services"]]
                try:
                    with isolated(source, services, args.image, task / "solution" if oracle else None) as nodes:
                        result = grade(*nodes, pinned, oracle,
                                       answer_file.read_text() if oracle and answer_file.is_file() else None,
                                       stock_oracle=bool(oracle))
                    write(path, result)
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as error:
                    print(task.name, label, type(error).__name__, flush=True)
            if path.exists():
                metrics = json.loads(path.read_text())["metrics"]
                row[label] = {"reward": metrics["reward"], "outcome": metrics["outcome_code"],
                              "evidence": str(ref), "sha256": sha256(path.read_bytes()).hexdigest()}
            else:
                row[label] = {"status": "unrun_or_infrastructure_error"}
        row["controls_pass"] = (row["oracle"].get("reward") == 1 and row["nop"].get("reward") == 0
                                and row["oracle"].get("outcome") == 0 and row["nop"].get("outcome") == 1)
        print(task.name, row["controls_pass"], flush=True)
    assert Counter(row["batch"] for row in rows) == {2: 12, 3: 16, 4: 5}
    if args.partition is None and args.batch is None:
        write(args.output / "screening.json", {"upstream_revision": PIN, "upstream_task_counts": kinds, "tasks": rows})


if __name__ == "__main__":
    main()
