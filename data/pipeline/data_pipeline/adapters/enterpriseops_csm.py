"""Import CSM evidence produced by the pinned native MCP harness."""

from .enterpriseops_hr import EnterpriseOpsHRAdapter


class EnterpriseOpsCSMAdapter(EnterpriseOpsHRAdapter):
    def replay(self, task, trajectory):
        raise NotImplementedError("CSM native replay is available in the benchmark-local audit harness")

    def validate_policy(self, row, trajectory):
        return {"protocol_valid": False, "policy_attestation": "archive only"}

    def probe_tool(self, environment, call, category, retries):
        raise NotImplementedError("CSM probes require an isolated native server and fixed seed")
