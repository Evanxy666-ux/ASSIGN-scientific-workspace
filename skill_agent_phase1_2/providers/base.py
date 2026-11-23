"""Provider contracts shared by separate planner and SynCraft budgets."""
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Protocol
from urllib.parse import urlsplit
import re
from ..scientific.contracts import canonical_json, digest


class ProviderError(ValueError):
    pass


class ProviderDisabled(ProviderError):
    pass


class ProviderUnknown(ProviderError):
    """Possibly accepted external call: reconcile; never automatically resubmit."""


_SECRET_TEXT = re.compile(r"(?i)(?:sk-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._~+/=-]+|(?:api[_ -]?key|token|password|secret|cookie|authorization)\s*[:=]\s*\S+|-----BEGIN(?: [A-Z]+)? PRIVATE KEY-----[\s\S]*?-----END(?: [A-Z]+)? PRIVATE KEY-----)")
_SECRET_KEYS = {"apikey", "authorization", "password", "passwd", "secret", "cookie", "setcookie", "privatekey", "credentials", "credentialreference", "token", "accesstoken", "refreshtoken", "sshkey"}


def scrub_text(value):
    """Redact credential-looking text without altering ordinary isomeric SMILES."""
    return _SECRET_TEXT.sub("<REDACTED>", value)


def sanitize_data(value, *, _depth=0):
    """Recursively remove credential fields before persistence or outbound JSON."""
    if _depth > 20:
        raise ProviderDisabled("OUTBOUND_OBJECT_NESTING_LIMIT")
    if isinstance(value, dict):
        clean = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ProviderDisabled("JSON_OBJECT_KEYS_MUST_BE_STRINGS")
            normalized = re.sub(r"[^a-z0-9]", "", key.lower())
            secret = normalized in _SECRET_KEYS or normalized.endswith(("apikey", "password", "privatekey", "secret", "cookie")) or (normalized.endswith("token") and isinstance(item, str))
            if not secret:
                clean[key] = sanitize_data(item, _depth=_depth+1)
        return clean
    if isinstance(value, (list, tuple)):
        return [sanitize_data(item, _depth=_depth+1) for item in value]
    if isinstance(value, str):
        return scrub_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        # Reject NaN/infinity through the same finite JSON contract.
        canonical_json(value)
        return value
    raise ProviderDisabled("OUTBOUND_JSON_VALUE_TYPE_INVALID")


def sanitized_request(request):
    if not isinstance(request, dict):
        raise ProviderDisabled("REQUEST_OBJECT_REQUIRED")
    return {**request, "data": sanitize_data(request.get("data"))}


def money(value):
    try:
        amount = Decimal(str(value))
    except (ValueError, InvalidOperation) as error:
        raise ProviderError("INVALID_COST_CONFIGURATION") from error
    if not amount.is_finite() or amount < 0:
        raise ProviderError("INVALID_COST_CONFIGURATION")
    return amount


@dataclass(frozen=True)
class ProviderConfig:
    provider_id: str = ""
    model_id: str = ""
    endpoint: str = ""
    purpose: str = "PLANNER_DECISION"
    retention_policy: str = ""
    credential_reference: str = ""
    input_cost_per_million: str = "0"
    output_cost_per_million: str = "0"
    max_output_tokens: int = 0
    max_input_bytes: int = 0
    timeout_seconds: int = 30
    enabled: bool = False
    transport_qualified: bool = False

    def to_dict(self):
        return asdict(self)

    @property
    def sha256(self):
        return digest(self.to_dict())

    def validate(self):
        if self.enabled is not True or not all((self.provider_id, self.model_id, self.endpoint, self.retention_policy, self.credential_reference)):
            raise ProviderDisabled("PROVIDER_MODEL_DESTINATION_RETENTION_CREDENTIAL_REFERENCE_REQUIRED")
        url = urlsplit(self.endpoint)
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ProviderDisabled("EXACT_HTTPS_DESTINATION_REQUIRED")
        if self.model_id.lower() in {"auto", "default", "latest"} or self.model_id.endswith("-latest"):
            raise ProviderDisabled("EXACT_MODEL_ID_REQUIRED")
        if self.purpose not in {"PLANNER_DECISION", "SYNCRAFT_GENERATION"}:
            raise ProviderDisabled("PURPOSE_NOT_ALLOWED")
        if type(self.max_output_tokens) is not int or not 1 <= self.max_output_tokens <= 32768 or type(self.max_input_bytes) is not int or not 1 <= self.max_input_bytes <= 1_000_000:
            raise ProviderDisabled("BOUNDED_TOKEN_AND_DATA_CONFIGURATION_REQUIRED")
        if not 1 <= self.timeout_seconds <= 120 or money(self.input_cost_per_million) <= 0 or money(self.output_cost_per_million) <= 0:
            raise ProviderDisabled("EXPLICIT_COST_AND_TIMEOUT_CONFIGURATION_REQUIRED")


@dataclass(frozen=True)
class ProviderAuthorization:
    """Construct only from trusted persisted approvals, never model output."""
    approval_id: str
    research_id: str
    provider_id: str
    model_id: str
    endpoint: str
    purpose: str
    expires_at: str
    allowed_fields: tuple[str, ...]
    allowed_data_ids: tuple[str, ...]
    max_calls: int = 0
    max_tokens: int = 0
    max_cost: str = "0"
    approved: bool = False

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class ProviderResult:
    request_id: str
    request_sha256: str
    response_sha256: str
    provider_id: str
    model_id: str
    response_id: str
    purpose: str
    content: dict
    input_tokens: int
    output_tokens: int
    actual_cost: str
    mode: str

    def to_dict(self):
        return asdict(self)


class Provider(Protocol):
    config: ProviderConfig
    def preflight(self, request, authorization, budget): ...
    def complete(self, request, authorization, budget): ...


def check_authorization(config, request, authorization, budget):
    config.validate()
    if not isinstance(authorization, ProviderAuthorization):
        raise ProviderDisabled("TRUSTED_APPROVAL_OBJECT_REQUIRED")
    try:
        expiry = datetime.fromisoformat(authorization.expires_at.replace("Z", "+00:00"))
        valid_time = expiry.tzinfo is not None and expiry > datetime.now(timezone.utc)
    except ValueError:
        valid_time = False
    if authorization.approved is not True or not valid_time or not authorization.approval_id:
        raise ProviderDisabled("EXPLICIT_VALID_APPROVAL_REQUIRED")
    for field in ("provider_id", "model_id", "endpoint", "purpose"):
        if getattr(authorization, field) != getattr(config, field):
            raise ProviderDisabled("APPROVAL_PROVIDER_MODEL_DESTINATION_PURPOSE_MISMATCH")
    if set(request) != {"request_id", "research_id", "purpose", "data_ids", "data"} or request["research_id"] != authorization.research_id or request["purpose"] != config.purpose:
        raise ProviderDisabled("REQUEST_RESEARCH_OR_PURPOSE_SCOPE_MISMATCH")
    if not isinstance(request["data"], dict) or not set(request["data"]) <= set(authorization.allowed_fields) or not set(request["data_ids"]) <= set(authorization.allowed_data_ids):
        raise ProviderDisabled("OUTBOUND_FIELDS_OR_DATA_IDS_NOT_APPROVED")
    if not isinstance(request["request_id"], str) or not request["request_id"] or len(canonical_json(request["data"]).encode()) > config.max_input_bytes:
        raise ProviderDisabled("REQUEST_ID_OR_OUTBOUND_DATA_LIMIT")
    if type(authorization.max_calls) is not int or not 1 <= authorization.max_calls <= 32 or type(authorization.max_tokens) is not int or authorization.max_tokens < 1 or money(authorization.max_cost) <= 0:
        raise ProviderDisabled("EXTERNAL_BUDGET_DEFAULT_ZERO")
    if not isinstance(budget, dict) or not {"calls_used", "tokens_reserved", "cost_reserved"} <= budget.keys():
        raise ProviderDisabled("PERSISTED_BUDGET_SNAPSHOT_REQUIRED")
    if any(type(budget[k]) is not int or budget[k] < 0 for k in ("calls_used", "tokens_reserved")):
        raise ProviderDisabled("INVALID_PERSISTED_BUDGET")
    if budget["calls_used"] >= min(32, authorization.max_calls):
        raise ProviderDisabled("MODEL_CALL_BUDGET_EXHAUSTED")
