"""Import benchmark-local EnterpriseOps-Gym ITSM evidence."""

from .enterpriseops_hr import EnterpriseOpsHRAdapter


class EnterpriseOpsITSMAdapter(EnterpriseOpsHRAdapter):
    def replay(self, task, trajectory):
        raise NotImplementedError("Use the native ITSM server to replay reference calls")

    def validate_policy(self, row, trajectory):
        return {"protocol_valid": False, "policy_attestation": "archive only"}

    def probe_tool(self, environment, call, category, retries):
        raise NotImplementedError("ITSM probes require a native server and an isolated seed")
