"""Research-owned CPU model evidence for one registered parent/derivative pair."""
import csv
import io
import json
from uuid import UUID

from fastapi import HTTPException, Request, Response
from typing import Literal

from . import cpu_admet
from .cpu_research import owned, ticket
from .cpu_storage import get_blob, put_blob, sha
from .models import StrictModel
from ..scientific.contracts import digest
from ..scientific.m1_admet import invoke

PROPOSAL = "/syncraft/generations/{gid}/proposals/{pid}"
GROUPS = {
    "Absorption": {"Caco2_Wang", "HIA_Hou", "PAMPA_NCATS", "Pgp_Broccatelli", "Bioavailability_Ma"},
    "Distribution": {"BBB_Martins", "PPBR_AZ", "VDss_Lombardo"},
    "Metabolism": {eid for eid in cpu_admet.EXPECTED if eid.startswith("CYP")},
    # In vitro hepatic clearance and overall half-life are elimination measurements.
    # None of these directly measures excretion by the kidney or biliary system.
    "Elimination": {"Half_Life_Obach", "Clearance_Hepatocyte_AZ", "Clearance_Microsome_AZ"},
    "Toxicity": {"LD50_Zhu", "hERG", "ClinTox", "AMES", "DILI", "Carcinogens_Lagunin", "Skin_Reaction"}
                | {eid for eid in cpu_admet.EXPECTED if eid.startswith(("NR-", "SR-"))},
}
# Aqueous solubility, lipophilicity and hydration free energy are physicochemical endpoints.
GROUP = {eid: group for group, names in GROUPS.items() for eid in names}
CONTRACT = ("device", "versions", "checkpoint_hashes", "endpoint_metadata_sha256", "method_sha256", "parameters")


class Run(StrictModel):
    role: Literal["parent", "child"]


def pair(conn, rid, gid, pid):
    from .cpu_derivative_detail import resolve_proposal
    edit = resolve_proposal(conn, rid, gid, pid)
    screen = owned(conn, rid, edit["version_id"], "CPU_SCREEN")
    parent = next((c for c in screen["candidates"] if c["identity_hash"] == edit["parent_identity_hash"]), None)
    child = {"identity": edit["child"]["identity"], "identity_hash": edit["child_identity_hash"],
             "mol_id": edit["child"]["identity"]["full_inchikey"]}
    if parent is None or parent["identity"]["full_inchikey"] != edit["parent"]["identity"]["full_inchikey"]:
        raise HTTPException(409, "ADMET_PARENT_SCOPE_MISMATCH")
    return edit, parent, child


def same_contract(doc, contract):
    return all(doc.get(k) is not None and doc[k] == contract.get(k) for k in CONTRACT)


def verify_source(item, molecule):
    raw = get_blob(item["source_sha256"])
    doc, _ = cpu_admet.decode_result(raw)
    receipt = cpu_admet.extract(raw, [molecule], molecule)
    expected_input = {"key": molecule["identity"]["full_inchikey"],
                      "smiles": molecule["identity"]["canonical_isomeric_smiles"]}
    if (doc.get("execution_provenance") != "REAL_COMPUTED" or doc.get("new_local_model_inference") is not True
            or doc["input_sha256"] != sha(json.dumps(expected_input, sort_keys=True).encode())
            or len(receipt["endpoints"]) != len(cpu_admet.EXPECTED) or receipt["uninterpreted_endpoint_count"]
            or sorted(receipt["endpoints"],key=lambda e:e["endpoint_id"]) != sorted(item["endpoints"],key=lambda e:e["endpoint_id"])
            or receipt["weights_sha256"] != item["weights_sha256"] or item["full_inchikey"] != receipt["full_inchikey"]):
        raise HTTPException(409, "ADMET_RESULT_BINDING_MISMATCH")
    return doc["provenance"]


def real_results(conn, rid, molecule, version=None):
    query = """SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s
               AND metadata->>'identity_hash'=%s AND metadata->>'execution_origin'='LOCAL_CPU_INFERENCE'
               AND metadata->>'provenance'='REAL_COMPUTED'
               AND (%s::text IS NULL OR metadata->>'version_id'=%s)
               ORDER BY created_at DESC, id DESC"""
    rows = conn.execute(query, (rid,cpu_admet.KIND,molecule["identity_hash"],version,version))
    for row in rows:
        yield row["metadata"]


def model_result(conn, rid, molecule, version, lineage):
    contract = invoke(contract=True)
    uid = molecule["identity_hash"]
    identity = molecule["identity"]
    key = digest([str(version), uid, identity["full_inchikey"], identity["canonical_isomeric_smiles"], contract])
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"{rid}/cpu-admet/{uid}",))
    for source in real_results(conn, rid, molecule):
        if same_contract(verify_source(source, molecule), contract):
            if source["version_id"] == str(version):
                return source
            data = {**source, "reused_result_id": source["id"], "version_id": str(version), "lineage": lineage}
            return ticket(conn, rid, cpu_admet.KIND, key, data)[0]
    doc = invoke(identity["canonical_isomeric_smiles"], identity["full_inchikey"])
    if not same_contract(doc["provenance"], contract):
        raise HTTPException(409, "ADMET_RUNTIME_CONTRACT_CHANGED")
    return persist_result(conn, rid, molecule, version, lineage, doc, contract)


def persist_result(conn, rid, molecule, version, lineage, doc, contract):
    identity = molecule["identity"]
    key = digest([str(version), molecule["identity_hash"], identity["full_inchikey"],
                  identity["canonical_isomeric_smiles"], contract])
    raw = json.dumps(doc, sort_keys=True, allow_nan=False).encode()
    data = cpu_admet.extract(raw, [molecule], molecule)
    if len(data["endpoints"]) != len(cpu_admet.EXPECTED) or data["uninterpreted_endpoint_count"]:
        raise HTTPException(409, "ADMET_ENDPOINT_SET_MISMATCH")
    put_blob(raw)
    data.update(version_id=str(version), local_inference=True, provenance="REAL_COMPUTED",
                execution_origin="LOCAL_CPU_INFERENCE", source_attestation="LOCAL_TOOL_RECEIPT",
                runtime_contract=contract, contract_sha256=digest(contract), lineage=lineage)
    verify_source(data, molecule)
    return ticket(conn, rid, cpu_admet.KIND, key, data)[0]


def compare(parent, child):
    def indexed(item):
        return {r["endpoint_id"]: r for r in item["endpoints"]} if item else {}
    p, c = indexed(parent), indexed(child)
    same = bool(parent and child and parent.get("contract_sha256") and parent["contract_sha256"] == child.get("contract_sha256"))
    rows = []
    for endpoint, (task, units) in cpu_admet.EXPECTED.items():
        a, b = p.get(endpoint), c.get(endpoint)
        av = a["value"] if a else None
        bv = b["value"] if b else None
        if not a or not b:
            status = "NOT_AVAILABLE"
        elif not same:
            status = "CONTRACT_MISMATCH"
        elif a["status"] != "SOURCE_RANGE_VALID" or b["status"] != "SOURCE_RANGE_VALID":
            status = "ENDPOINT_NOT_QUALIFIED"
        else:
            status = "COMPARABLE"
        probability = task == "classification"
        delta = ((bv - av) * (100 if probability else 1)) if status == "COMPARABLE" else None
        rows.append({"endpoint_id":endpoint,"group":GROUP.get(endpoint,"Physicochemical"),"task_type":task,
                     "units":"probability" if probability else units,"parent_value":av,"child_value":bv,
                     "parent_status":a["status"] if a else "NOT_AVAILABLE",
                     "child_status":b["status"] if b else "NOT_AVAILABLE",
                     "delta":delta,"delta_units":"pp" if probability else units,"status":status})
    return {"parent":parent,"child":child,"rows":rows,"comparable":same,"eligible":True,
            "applicability":"NOT_ESTABLISHED","experimental_measurement":False}


def comparison(conn, rid, gid, pid):
    edit, p, c = pair(conn,rid,gid,pid)
    values = []
    for molecule in (p,c):
        item = next(real_results(conn,rid,molecule,edit["version_id"]),None)
        if item:
            contract = verify_source(item,molecule)
            complete = all(k in contract for k in CONTRACT)
            item = {**item, "contract_sha256":digest({k:contract[k] for k in CONTRACT}) if complete else None}
        values.append(item)
    result = compare(*values)
    result["binding"] = {"research_id":str(rid),"version_id":edit["version_id"],"generation_id":str(gid),
                         "proposal_id":str(pid),"derivative_id":edit["registered_child_id"],
                         "parent_identity":p["identity"]["full_inchikey"],"child_identity":c["identity"]["full_inchikey"],
                         "edit_sha256":edit["artifact_hash"]}
    return result


def comparison_csv(result):
    stream = io.StringIO(newline="")
    columns = ["endpoint_id","group","task_type","units","parent_value","child_value","delta","delta_units",
               "status","parent_status","child_status"]
    binding = result["binding"]
    provenance = {"applicability":result["applicability"]}
    for side in ("parent","child"):
        item = result[side] or {}
        for field in ("model","model_version","source_sha256","contract_sha256","provenance"):
            provenance[side+"_"+field] = item.get(field)
    writer = csv.DictWriter(stream, fieldnames=[*binding,*provenance,*columns])
    writer.writeheader()
    for row in result["rows"]:
        writer.writerow({**binding, **provenance, **row})
    return stream.getvalue().encode("utf-8-sig")


def mount(api, db, mutate):
    @api.get(PROPOSAL+"/admet")
    def review(rid:UUID,gid:UUID,pid:UUID):
        with db.transaction() as conn:
            return comparison(conn,rid,gid,pid)

    @api.post(PROPOSAL+"/admet")
    async def run(rid:UUID,gid:UUID,pid:UUID,body:Run,request:Request):
        def execute(conn):
            edit,parent,child = pair(conn,rid,gid,pid)
            lineage = {"role":body.role,"generation_id":str(gid),"proposal_id":str(pid),
                       "edit_sha256":edit["artifact_hash"],"derivative_id":edit["registered_child_id"]}
            try:
                return model_result(conn,rid,parent if body.role == "parent" else child,edit["version_id"],lineage)
            except ValueError as exc:
                raise HTTPException(422,str(exc)) from None
        return await mutate(request,execute)

    @api.get(PROPOSAL+"/admet.csv")
    def download(rid:UUID,gid:UUID,pid:UUID):
        with db.transaction() as conn:
            result = comparison(conn,rid,gid,pid)
        raw = comparison_csv(result)
        return Response(raw, media_type="text/csv", headers={"X-Content-SHA256":sha(raw),
                        "Content-Disposition":f'attachment; filename="admet-{pid}.csv"'})
