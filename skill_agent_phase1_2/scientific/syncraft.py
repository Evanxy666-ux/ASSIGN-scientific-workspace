"""Separate SynCraft generation proposals from reconstruction and evaluation."""
import json
from ..providers.base import ProviderDisabled, sanitize_data, sanitized_request, scrub_text
from .contracts import canonical_json, digest, is_sha256
from .edit_validation import OPERATIONS, validate_operations, EditValidationError


def parse_generation(content):
    if isinstance(content, str):
        if len(content) > 100_000:
            raise EditValidationError("GENERATION_RESPONSE_TOO_LARGE")
        try:
            content = json.loads(content)
        except json.JSONDecodeError as error:
            raise EditValidationError("STRICT_GENERATION_JSON_REQUIRED") from error
    if not isinstance(content, dict) or set(content) != {"operations", "brief_rationale"} or not isinstance(content["brief_rationale"], str) or len(content["brief_rationale"]) > 600:
        raise EditValidationError("GENERATION_SCHEMA_INVALID")
    return {"operations": validate_operations(content["operations"]), "brief_rationale": scrub_text(content["brief_rationale"])}


def generation_job(*, research_id, parent_id, parent_identity_sha256, mapped_smiles, evidence_ids, objective, max_proposals=1, contract_version=None, source_run_id=None):
    if not research_id or not parent_id or not is_sha256(parent_identity_sha256) or not mapped_smiles or max_proposals != 1 or not isinstance(objective, str) or not 1 <= len(objective) <= 600:
        raise EditValidationError("BOUNDED_GENERATION_REQUEST_REQUIRED")
    data = {"parent_id": parent_id, "parent_identity_sha256": parent_identity_sha256, "mapped_smiles": mapped_smiles,
            "evidence_ids": list(evidence_ids), "objective": objective, "allowed_operations": OPERATIONS, "max_proposals": 1}
    if contract_version is not None:
        from .edit_proposal_schema import EDIT_CONTRACT_VERSION, LEGACY_TYPED_VERSION, contract_binding
        if contract_version not in (EDIT_CONTRACT_VERSION,LEGACY_TYPED_VERSION):
            raise EditValidationError('UNKNOWN_GENERATION_CONTRACT')
        data['contract_binding'] = contract_binding(contract_version)
        if not isinstance(source_run_id, str) or not source_run_id:
            raise EditValidationError('SOURCE_RUN_ID_REQUIRED_FOR_VERSIONED_GENERATION')
        data['source_run_id'] = source_run_id
    job = {"research_id": research_id, "purpose": "SYNCRAFT_GENERATION", "data_ids": [parent_id, *evidence_ids], "data": sanitize_data(data)}
    return {**job, "request_id": "syncraft-" + digest(job)}


class PostgresGenerationStore:
    """Uses assign_syncraft_calls in the main platform PostgreSQL database."""
    kind = "POSTGRESQL"

    def __init__(self, connection_factory):
        self.connection_factory = connection_factory

    def claim(self, request_id, request_sha256, reservation_id):
        with self.connection_factory() as connection:
            with connection.cursor() as cursor:
                cursor.execute("INSERT INTO assign_syncraft_calls(request_id,request_sha256,reservation_id,status) VALUES(%s,%s,%s,'INTENT') ON CONFLICT DO NOTHING RETURNING request_id", (request_id, request_sha256, reservation_id))
                created = cursor.fetchone() is not None
                cursor.execute("SELECT request_sha256,status,result FROM assign_syncraft_calls WHERE request_id=%s", (request_id,))
                sha, status, result = cursor.fetchone()
                if sha != request_sha256:
                    raise ProviderDisabled("GENERATION_REQUEST_ID_CONFLICT")
                if isinstance(result, str):
                    result = json.loads(result)
        return {"status": "CLAIMED" if created else status, "result": result}

    def finish(self, request_id, request_sha256, result):
        with self.connection_factory() as connection:
            with connection.cursor() as cursor:
                cursor.execute("UPDATE assign_syncraft_calls SET status='COMPLETED',result=%s::jsonb,updated_at=now() WHERE request_id=%s AND request_sha256=%s AND status='INTENT'", (canonical_json(result), request_id, request_sha256))
                if cursor.rowcount != 1:
                    raise ProviderDisabled("GENERATION_COMPLETION_WITHOUT_OWNED_INTENT")

    def mark_unknown(self, request_id, request_sha256):
        with self.connection_factory() as connection:
            with connection.cursor() as cursor:
                cursor.execute("UPDATE assign_syncraft_calls SET status='UNKNOWN',updated_at=now() WHERE request_id=%s AND request_sha256=%s AND status='INTENT'", (request_id, request_sha256))


class SynCraftAdapter:
    def __init__(self, provider, intent_store=None):
        if provider.config.purpose != "SYNCRAFT_GENERATION":
            raise ProviderDisabled("SYNCRAFT_REQUIRES_SEPARATE_PURPOSE_CONFIG_AND_BUDGET")
        self.provider = provider
        self.intent_store = intent_store

    def capabilities(self):
        return {"generation_transport": self.provider.mode, "production_default": "DISABLED", "reconstruction": "BOUND_LOCAL_RDKIT_FUNCTIONS",
                "full_legacy_pipeline": False, "docking": False, "real_generation_acceptance": "NOT_VERIFIED"}

    def preflight(self, request, authorization, budget):
        return self.provider.preflight(request, authorization, budget)

    def propose(self, request, authorization, budget, *, persisted_intent):
        """Caller must reserve budget and persist intent in the platform first."""
        request = sanitized_request(request)
        if not isinstance(persisted_intent, dict) or persisted_intent.get("request_sha256") != digest(request) or persisted_intent.get("request_id") != request["request_id"] or persisted_intent.get("status") != "INTENT" or not persisted_intent.get("reservation_id"):
            raise ProviderDisabled("DURABLE_GENERATION_INTENT_AND_RESERVATION_REQUIRED")
        if self.intent_store is None or (self.provider.mode != "TEST_DOUBLE" and self.intent_store.kind != "POSTGRESQL"):
            raise ProviderDisabled("PERSISTENT_GENERATION_CALL_STORE_REQUIRED")
        self.provider.preflight(request, authorization, budget)
        claim = self.intent_store.claim(request["request_id"], digest(request), persisted_intent["reservation_id"])
        if claim["status"] == "COMPLETED":
            return claim["result"]
        if claim["status"] != "CLAIMED":
            raise ProviderDisabled("GENERATION_CALL_PENDING_OR_UNKNOWN_RECONCILE_NO_RESUBMISSION")
        try:
            result = self.provider.complete(request, authorization, budget)
        except Exception:
            self.intent_store.mark_unknown(request["request_id"], digest(request))
            raise
        try:
            if 'contract_binding' in request['data']:
                from .edit_proposal_schema import parse_typed_generation, require_binding
                require_binding(request['data'])
                parsed = parse_typed_generation(result.content,contract_version=request['data']['contract_binding']['contract_version'])
            else:
                parsed = parse_generation(result.content)
            status, error = "PROPOSED_PENDING_RECONSTRUCTION", None
        except EditValidationError as exc:
            parsed, status, error = None, "REJECTED_PROPOSAL", str(exc)
            error_detail = exc.detail()
        bundle = {"proposal_id": "proposal-"+digest({"request": request["request_id"], "response": result.response_sha256}), "parent_id": request["data"]["parent_id"],
                "parent_identity_sha256": request["data"]["parent_identity_sha256"], "request_sha256": digest(request), "provider_receipt": {k: v for k, v in result.to_dict().items() if k != "content"},
                "proposal": parsed, "status": status, "error": error, "mode": result.mode, "scientific_status": "NOT_EVALUATED", "new_derivative_registered": False,
                "new_model_generation": result.mode == "REGISTERED_PRODUCTION", "real_generation_acceptance": "NOT_VERIFIED", "automatic_regeneration": False}
        if 'contract_binding' in request['data']:
            bundle.update(contract_binding=request['data']['contract_binding'], source_run_id=request['data']['source_run_id'])
        if error:
            bundle['error_detail'] = error_detail
        self.intent_store.finish(request["request_id"], digest(request), bundle)
        return bundle
