"""Read prior ADMET-AI results as research-scoped evidence. No model is invoked."""
import base64
import binascii
import json
import math
import re
from time import monotonic
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from typing import Annotated
from pydantic import Field, model_validator

from . import research_management
from .cpu_research import current_candidate, owned, ticket
from .cpu_storage import get_blob, put_blob, sha
from .models import StrictModel
from ..scientific.contracts import digest


KIND = "CPU_ADMET_RESULT"
# Endpoint names, unit labels and task types are the ADMET-AI 2.0.1 output schema.
CLASSIFIERS = (
    "HIA_Hou Bioavailability_Ma PAMPA_NCATS Pgp_Broccatelli BBB_Martins CYP1A2_Veith "
    "CYP2C19_Veith CYP2C9_Veith CYP2D6_Veith CYP3A4_Veith CYP2C9_Substrate_CarbonMangels "
    "CYP2D6_Substrate_CarbonMangels CYP3A4_Substrate_CarbonMangels hERG ClinTox AMES DILI "
    "Carcinogens_Lagunin Skin_Reaction NR-AR NR-AR-LBD NR-AhR NR-Aromatase NR-ER NR-ER-LBD "
    "NR-PPAR-gamma SR-ARE SR-ATAD5 SR-HSE SR-MMP SR-p53"
).split()
REGRESSIONS = {
    "Caco2_Wang":"log(10^-6 cm/s)", "Solubility_AqSolDB":"log(mol/L)", "PPBR_AZ":"%",
    "Half_Life_Obach":"hr", "Clearance_Hepatocyte_AZ":"uL/min/10^6 cells", "Clearance_Microsome_AZ":"uL/min/mg",
    "Lipophilicity_AstraZeneca":"log-ratio", "LD50_Zhu":"log(1/(mol/kg))",
    "HydrationFreeEnergy_FreeSolv":"kcal/mol", "VDss_Lombardo":"L/kg",
}
EXPECTED = {k: ("classification", "-") for k in CLASSIFIERS} | {k: ("regression", u) for k, u in REGRESSIONS.items()}
HEX = re.compile(r"^[0-9a-f]{64}$")
LIMIT = 1_000_000


class Prediction(StrictModel):
    version_id: UUID
    identity_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class BatchPrediction(StrictModel):
    version_id: UUID
    identity_hashes: list[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]] | None = Field(default=None, min_length=1, max_length=20)
    include_uncomputed: bool = Field(default=False, strict=True)
    include_derivatives: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def validate_selection(self):
        if (self.identity_hashes is not None) == self.include_uncomputed:
            raise ValueError("Choose one batch selection mode")
        if self.identity_hashes and len(set(self.identity_hashes)) != len(self.identity_hashes):
            raise ValueError("Duplicate batch identities")
        return self


class ResultFile(StrictModel):
    version_id: UUID
    identity_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    content_base64: str = Field(min_length=4, max_length=1_333_336)


def reject(reason):
    raise HTTPException(status_code=422, detail="ADMET_" + reason)


def object_pairs(pairs):
    value = dict(pairs)
    if len(pairs) != len(value):
        reject("DUPLICATE_JSON_KEY")
    return value


def decode_result(raw):
    try:
        if not raw or len(raw) > LIMIT:
            reject("INPUT_SIZE_LIMIT")
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=object_pairs,
                          parse_constant=lambda _: reject("NONFINITE_NUMBER"))
    except (ValueError, RecursionError, UnicodeError):
        reject("INVALID_JSON")
    if not isinstance(data, dict) or data.get("model") != "ADMET-AI 2.0.1" or data.get("experimental_measurements") is not False:
        reject("UNSUPPORTED_RESULT_CONTRACT")
    facts = data.get("provenance")
    if not isinstance(facts, dict) or not isinstance(facts.get("versions"), dict):
        reject("MODEL_METADATA_MISSING")
    if facts["versions"].get("admet-ai") != "2.0.1" or facts.get("device") != "cpu":
        reject("MODEL_METADATA_MISMATCH")
    weights = facts.get("checkpoint_hashes")
    if (not isinstance(weights, list) or len(weights) != 10
            or not all(isinstance(h, str) and HEX.fullmatch(h) for h in weights)
            or len(set(weights)) != len(weights)):
        reject("WEIGHTS_METADATA_INVALID")
    if not isinstance(data.get("input_sha256"), str) or not HEX.fullmatch(data["input_sha256"]):
        reject("SOURCE_INPUT_HASH_MISSING")
    origin = data.get("execution_provenance")
    if origin == "SIMULATED":
        evidence = "SIMULATED"
    elif origin in (None, "REAL_COMPUTED", "REPLAYED") and data.get("new_local_model_inference") is True:
        evidence = "REPLAYED"
    else:
        reject("SOURCE_PROVENANCE_INVALID")
    return data, evidence


def extract(raw, candidates, selected):
    doc, provenance = decode_result(raw)
    records = doc.get("records")
    if not isinstance(records, list) or not 1 <= len(records) <= 500:
        reject("RECORDS_INVALID")
    allowed = {(c["identity"]["full_inchikey"], c["identity"]["canonical_isomeric_smiles"]): c
               for c in candidates}
    seen = set()
    chosen = None
    for r in records:
        if not isinstance(r, dict):
            reject("RECORDS_INVALID")
        key, smiles = r.get("full_inchikey"), r.get("canonical_isomeric_smiles")
        if not isinstance(key, str) or not isinstance(smiles, str) or (key, smiles) not in allowed:
            reject("IDENTITY_OUTSIDE_SCREENING")
        if (key, smiles) in seen:
            reject("DUPLICATE_SOURCE_IDENTITY")
        seen.add((key, smiles))
        if allowed[(key, smiles)]["identity_hash"] == selected["identity_hash"]:
            chosen = r
    if chosen is None:
        reject("SELECTED_IDENTITY_MISSING")
    endpoints = chosen.get("endpoints")
    if not isinstance(endpoints, dict) or not 1 <= len(endpoints) <= 100:
        reject("ENDPOINTS_INVALID")
    accepted = []
    for eid, (task, unit) in EXPECTED.items():
        if eid not in endpoints:
            continue
        row = endpoints[eid]
        if (not isinstance(row, dict) or row.get("units") != unit or row.get("task_type") != task
                or row.get("endpoint_id") != eid or row.get("experimental_measurement") is not False):
            reject("ENDPOINT_UNIT_OR_TYPE_MISMATCH")
        number = row.get("raw_value")
        if row.get("status") == "NONFINITE_OUTPUT" and isinstance(number, str) and number.lower() in ("nan", "inf", "-inf"):
            accepted.append({"endpoint_id": eid, "value": None, "units": unit, "task_type": task,
                             "status": "NONFINITE_OUTPUT", "applicability": "NOT_ESTABLISHED"})
            continue
        if isinstance(number, bool) or not isinstance(number, (int, float)) or abs(number) > 1e300 or not math.isfinite(number):
            reject("ENDPOINT_VALUE_INVALID")
        status = row.get("status")
        if status not in ("RANGE_VALID", "INVALID_OUTPUT_RANGE"):
            reject("ENDPOINT_STATUS_INVALID")
        in_range = (task != "classification" or 0 <= number <= 1) and (eid != "PPBR_AZ" or 0 <= number <= 100)
        accepted.append({"endpoint_id": eid, "value": number, "units": unit, "task_type": task,
                         "status": "INVALID_OUTPUT_RANGE" if not in_range or status == "INVALID_OUTPUT_RANGE" else "SOURCE_RANGE_VALID",
                         "applicability": "NOT_ESTABLISHED"})
    if not accepted:
        reject("NO_SUPPORTED_ENDPOINT")
    return {"mol_id": selected["mol_id"], "identity_hash": selected["identity_hash"],
            "full_inchikey": selected["identity"]["full_inchikey"], "provenance": provenance,
            "execution_origin": "UPLOADED_EXTERNAL_RESULT", "source_attestation": "USER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED",
            "model": "ADMET-AI", "model_version": "2.0.1", "weights_sha256": doc["provenance"]["checkpoint_hashes"],
            "input_sha256_declared": doc["input_sha256"], "source_sha256": sha(raw), "endpoints": accepted,
            "uninterpreted_endpoint_count": len(endpoints) - len(accepted), "applicability": "NOT_ESTABLISHED",
            "local_inference": False, "experimental_measurement": False, "eligible_for_efficacy_or_safety_claim": False}


def predict_batch(conn, rid, body):
    from .cpu_admet_comparison import persist_result, real_results, same_contract, verify_source
    from ..scientific.m1_admet import invoke_batch

    started = monotonic()
    version = str(body.version_id)
    screen = owned(conn, rid, body.version_id, "CPU_SCREEN")
    candidates = {m["identity_hash"]: m for m in screen["candidates"]}
    if getattr(body,"include_derivatives",False) or any(uid not in candidates for uid in (body.identity_hashes or [])):
        from .cpu_molecule_library import catalog
        for entry in catalog(conn,rid).values():
            if entry["role"] != "DERIVATIVE" or entry.get("version_id") != version:
                continue
            child=owned(conn,rid,UUID(entry["id"]),"CPU_DERIVATIVE")
            candidates.setdefault(entry["identity_hash"],{"identity":child["identity"],"identity_hash":entry["identity_hash"],
                "smiles":entry["smiles"],"mol_id":entry["name"],"lineage":{"role":"derivative",
                "registered_child_id":entry["id"],"parent_identity_hash":entry["parent_identity_hash"]}})
    selected = body.identity_hashes or list(candidates)
    if any(uid not in candidates for uid in selected):
        reject("IDENTITY_OUTSIDE_SCREENING")
    # Lock in a consistent order for overlapping user-selected batches and single predictions.
    results, pending = {}, []
    for uid in sorted(selected):
        molecule = candidates[uid]
        saved = None
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"{rid}/cpu-admet/{uid}",))
        for source in real_results(conn, rid, molecule, version):
            if source.get("model_version") == "2.0.1" and source.get("model") == "ADMET-AI":
                verify_source(source, molecule)
                saved = source
                break
        if saved:
            results[uid] = saved
        elif len(pending) < 20:
            pending.append(uid)
    if pending:
        items = [{"smiles": candidates[uid]["identity"]["canonical_isomeric_smiles"],
                  "key": candidates[uid]["identity"]["full_inchikey"]} for uid in pending]
        try:
            response = invoke_batch(items)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        docs = response.get("results", [])
        if len(docs) != len(pending):
            reject("BATCH_OUTPUT_MISMATCH")
        for uid, doc in zip(pending, docs, strict=True):
            if not same_contract(doc.get("provenance", {}), response["provenance"]):
                reject("RUNTIME_CONTRACT_CHANGED")
            results[uid] = persist_result(conn, rid, candidates[uid], version, candidates[uid].get("lineage",{"role":"screened_candidate"}),
                                          doc, response["provenance"])
    skipped = len(results) - len(pending)
    returned = pending if body.include_uncomputed else selected
    return {"version_id": version, "computed_count": len(pending), "skipped_count": skipped,
            "remaining_count": len(selected)-len(results), "elapsed_ms": round((monotonic()-started)*1000),
            "results": [results[uid] for uid in returned]}


def router(db, mutate):
    api = APIRouter(prefix="/api/v1/researches/{rid}/cpu")

    @api.post("/admet-predictions")
    async def predict(rid:UUID,body:Prediction,request:Request):
        from .cpu_admet_comparison import model_result
        def execute(conn):
            selected = current_candidate(conn,rid,body)
            try:
                return model_result(conn,rid,selected,str(body.version_id),{"role":"screened_candidate"})
            except ValueError as exc:
                raise HTTPException(422,str(exc)) from None
        return await mutate(request,execute)

    @api.post("/admet-predictions/batch")
    async def batch(rid: UUID, body: BatchPrediction, request: Request):
        return await mutate(request, lambda conn: predict_batch(conn, rid, body))

    @api.post("/admet-results")
    async def upload(rid: UUID, body: ResultFile, request: Request):
        def save(conn):
            research_management.lookup(conn, rid)
            selected = current_candidate(conn, rid, body)
            screen = owned(conn, rid, body.version_id, "CPU_SCREEN")
            try:
                raw = base64.b64decode(body.content_base64, validate=True)
            except (ValueError, binascii.Error):
                reject("INVALID_BASE64")
            payload = extract(raw, screen["candidates"], selected)
            put_blob(raw)
            key = digest([KIND, str(body.version_id), selected["identity_hash"], payload["source_sha256"]])
            item, _ = ticket(conn, rid, KIND, key, {**payload, "version_id": str(body.version_id)})
            return item
        return await mutate(request, save)

    @api.get("/admet-results")
    def list_results(rid: UUID, version_id: UUID | None = None):
        with db.transaction() as conn:
            research_management.lookup(conn, rid)
            if version_id:
                owned(conn, rid, version_id, "CPU_SCREEN")
            rows = conn.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s "
                                "AND (%s::text IS NULL OR metadata->>'version_id'=%s) ORDER BY created_at DESC,id DESC",
                                (rid, KIND, str(version_id) if version_id else None, str(version_id) if version_id else None))
            return {"items": [r["metadata"] for r in rows]}

    @api.get("/admet-results/{result_id}/source")
    def original(rid: UUID, result_id: UUID):
        from fastapi.responses import Response
        with db.transaction() as conn:
            item = owned(conn, rid, result_id, KIND)
            raw = get_blob(item["source_sha256"])
            return Response(raw, media_type="application/json", headers={
                "Content-Disposition": 'attachment; filename="admet-source.json"',
                "X-Content-Type-Options": "nosniff", "ETag": '"' + item["source_sha256"] + '"'})
    from .cpu_admet_comparison import mount
    mount(api,db,mutate)
    return api
