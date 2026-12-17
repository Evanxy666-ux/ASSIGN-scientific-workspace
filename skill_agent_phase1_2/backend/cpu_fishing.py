"""Offline, research-scoped target fishing handoff. An import never launches a search."""
import base64
import binascii
import csv
import io
from zipfile import ZipFile, ZIP_DEFLATED
import json
import re
import subprocess
from typing import Literal
from uuid import UUID

from fastapi import BackgroundTasks, APIRouter, HTTPException, Request, Response
from pydantic import Field
from . import research_management
from .config import PROJECT, rdkit_command
from .cpu_research import current_candidate, owned, ticket
from .cpu_storage import get_blob, put_blob, sha
from .db import json_value, new_id
from .models import StrictModel
from ..scientific.contracts import canonical_json, digest
from ..scientific.fishing_importer import parse_discovery_csv


CONTRACT = "LOCAL_CPU_FISHING_HANDOFF_V1"


class Parent(StrictModel):
    version_id: UUID
    derivative_id: UUID | None = None
    identity_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ReturnFile(StrictModel):
    filename: str = Field(min_length=1, max_length=180, pattern=r'^[^\\/:*?"<>|\x00-\x1f]+$')
    content_base64: str = Field(min_length=4, max_length=1_333_336)
    source_kind: Literal["USER_SUPPLIED", "WORKFLOW_FIXTURE", "SIMULATED"]
    declared_query: bool = Field(default=False,strict=True)
    receipt_base64: str | None = Field(default=None, min_length=4, max_length=21_848)


def decode(encoded, maximum):
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise HTTPException(422, "FISHING_INVALID_ENCODING") from None
    if not 0 < len(raw) <= maximum:
        raise HTTPException(422, "FISHING_FILE_SIZE_LIMIT")
    return raw


def conformer(parent, handoff_id):
    request = {"smiles": parent["smiles"], "identity_hash": parent["identity_hash"],
               "full_inchikey": parent["identity"]["full_inchikey"], "handoff_id": str(handoff_id)}
    try:
        proc = subprocess.run(rdkit_command("skill_agent_phase1_2.scientific.cpu_fishing_3d"),
                              input=json.dumps(request).encode(), cwd=PROJECT, capture_output=True,
                              timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result = json.loads(proc.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise HTTPException(409, "FISHING_RDKIT_UNAVAILABLE") from None
    if proc.returncode:
        raise HTTPException(422, result.get("error", "FISHING_CONFORMER_FAILED"))
    raw, receipt = result["sdf"].encode("ascii"), result["receipt"]
    if (sha(raw) != receipt["sdf_sha256"] or receipt["identity_hash"] != request["identity_hash"]
            or receipt["full_inchikey"] != request["full_inchikey"]):
        raise HTTPException(409, "FISHING_ARTIFACT_IDENTITY_DRIFT")
    put_blob(raw)
    return receipt


def handoff_row(conn, rid, hid):
    row = conn.execute("""SELECT id,manifest,manifest_sha256,state,version FROM external_handoffs
        WHERE research_id=%s AND id=%s AND manifest->>'contract'=%s""", (rid,hid,CONTRACT)).fetchone()
    if not row:
        raise HTTPException(404, "FISHING_HANDOFF_NOT_FOUND")
    if digest(row["manifest"]) != row["manifest_sha256"]:
        raise HTTPException(409, "FISHING_MANIFEST_INTEGRITY")
    return row


def view(row, returns):
    if digest(row["manifest"]) != row["manifest_sha256"]:
        raise HTTPException(409, "FISHING_MANIFEST_INTEGRITY")
    return {**row["manifest"], "id": str(row["id"]), "manifest_sha256": row["manifest_sha256"],
            "state": row["state"], "returns": returns}


def summary(conn, rid, *, version_id=None, verify_artifacts=False):
    research_management.lookup(conn, rid)
    returns = {}
    version = str(version_id) if version_id is not None else None
    for row in conn.execute("""SELECT metadata FROM input_batches WHERE research_id=%s AND
            kind='CPU_FISHING_RETURN' AND (%s::text IS NULL OR metadata->>'version_id'=%s)
            ORDER BY created_at,id""", (rid,version,version)):
        attempt = row["metadata"]
        returns.setdefault(attempt["handoff_id"], []).append(attempt)
    items = [view(row, returns.get(str(row["id"]), [])) for row in conn.execute(
        """SELECT id,manifest,manifest_sha256,state FROM external_handoffs
           WHERE research_id=%s AND manifest->>'contract'=%s AND (%s::text IS NULL OR manifest->>'version_id'=%s)
           ORDER BY created_at DESC,id""", (rid,CONTRACT,version,version))]
    if verify_artifacts:
        for item in items:
            get_blob(item["manifest_sha256"])
            get_blob(item["sdf_sha256"])
            for attempt in item["returns"]:
                get_blob(attempt["source_sha256"])
                if attempt["receipt_sha256"]:
                    get_blob(attempt["receipt_sha256"])
    return items


def prepare(conn, rid, body):
    from .cpu_molecule_library import catalog
    if body.derivative_id:
        entry = catalog(conn, rid).get(str(body.derivative_id))
        if not entry or entry["role"] != "DERIVATIVE" or entry["identity_hash"] != body.identity_hash or entry.get("version_id") != str(body.version_id):
            raise HTTPException(422, "FISHING_DERIVATIVE_SCOPE_MISMATCH")
        registry = owned(conn, rid, body.derivative_id, "CPU_DERIVATIVE")
        parent = {"mol_id":entry["name"], "smiles":entry["smiles"], "identity_hash":body.identity_hash,
                  "identity":registry["identity"], "input_hash":entry["source"]}
    else:
        parent = current_candidate(conn, rid, body)
    chosen = conn.execute("""SELECT id FROM input_batches WHERE research_id=%s AND kind='CPU_SELECTION'
        AND metadata->>'version_id'=%s AND metadata->>'identity_hash'=%s
        ORDER BY created_at,id LIMIT 1""", (rid,str(body.version_id),body.identity_hash)).fetchone()
    subject_role = "DERIVATIVE" if body.derivative_id else "PARENT" if chosen else "SCREEN_CANDIDATE"
    keys = [CONTRACT,str(rid),str(body.version_id),body.identity_hash]
    if body.derivative_id:
        keys.append(str(body.derivative_id))
    elif not chosen:
        keys.append("SCREEN_CANDIDATE")
    key = digest(keys)
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))
    existing = conn.execute("SELECT id FROM external_handoffs WHERE research_id=%s AND request_fingerprint=%s",
                            (rid,key)).fetchone()
    if existing:
        return next(item for item in summary(conn,rid) if item["id"] == str(existing["id"]))
    matches = conn.execute("""SELECT m.id FROM molecules m JOIN source_chemical_bindings b
        ON m.source_record_id=b.source_record_id WHERE m.batch_id=%s AND b.identity_hash=%s
        AND m.identity_status='REGISTERED_AS_REPRESENTED' AND b.status='REGISTERED'""",
        (body.derivative_id or body.version_id,body.identity_hash)).fetchall()
    if body.derivative_id and not matches:
        sid,mid = new_id(),new_id()
        conn.execute("INSERT INTO source_records(id,batch_id,ordinal,raw_record) VALUES(%s,%s,0,%s)",
                     (sid,body.derivative_id,json_value({"derivative_id":str(body.derivative_id),"identity_hash":body.identity_hash})))
        conn.execute("INSERT INTO source_chemical_bindings(source_record_id,identity_hash,status,detail) VALUES(%s,%s,'REGISTERED',%s)",
                     (sid,body.identity_hash,json_value({"derivative_id":str(body.derivative_id)})))
        conn.execute("""INSERT INTO molecules(id,batch_id,source_record_id,external_id,role,smiles,identity_status,identity)
                        VALUES(%s,%s,%s,%s,'CANDIDATE',%s,'REGISTERED_AS_REPRESENTED',%s)""",
                     (mid,body.derivative_id,sid,parent["mol_id"],parent["smiles"],json_value(parent["identity"])))
        matches = [{"id": mid}]
    if len(matches) != 1:
        raise HTTPException(409, "FISHING_PARENT_REGISTRY_MISMATCH")
    hid = new_id()
    receipt = conformer(parent, hid)
    manifest = {"contract": CONTRACT, "research_id": str(rid), "handoff_id": str(hid),
        "version_id": str(body.version_id), "selection_id": str(chosen["id"]) if chosen and not body.derivative_id else None,
        "subject_role":subject_role, "derivative_id":str(body.derivative_id) if body.derivative_id else None, "identity_hash": body.identity_hash,
        "mol_id": parent["mol_id"], "full_inchikey": receipt["full_inchikey"], "input_sha256": parent["input_hash"],
        "sdf_sha256": receipt["sdf_sha256"], "receipt": receipt, "external_submission": "NOT_VERIFIED"}
    mh = put_blob(canonical_json(manifest).encode())
    state = "WAITING_EXTERNAL_DRUGCLIP_RESULT"
    conn.execute("""INSERT INTO external_handoffs(id,research_id,molecule_id,request_fingerprint,
        manifest,manifest_sha256,export_files,state) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (hid,rid,matches[0]["id"],key,json_value(manifest),mh,json_value({"sdf":receipt["sdf_sha256"]}),state))
    conn.execute("""INSERT INTO external_handoff_events(handoff_id,version,state,kind,payload)
        VALUES (%s,1,%s,'CPU_FISHING_QUERY_PREPARED',%s)""", (hid,state,json_value({"manifest_sha256": mh})))
    return view(handoff_row(conn,rid,hid), [])


def binding(records, receipt_bytes, expected, result_sha):
    """Only correlate explicitly supplied identifiers. Never assert provider attestation."""
    fields = ("query_sdf_sha256", "query_inchikey")
    def compare(row, keys):
        complete = True
        for key in keys:
            val = (row.get(key) or "").strip()
            if not val:
                complete = False
            elif val != expected_values[key]:
                return "CONFLICT"
        return "MATCH" if complete else "UNKNOWN"
    expected_values = dict(zip(fields, (expected["sdf_sha256"], expected["full_inchikey"])))
    expected_values["result_sha256"] = result_sha
    embedded = [compare(row["raw_record"], fields) for row in records]
    if "CONFLICT" in embedded:
        return "CONFLICT", ["CSV_QUERY_IDENTITY_MISMATCH"]
    matched = bool(embedded) and all(v == "MATCH" for v in embedded)
    if receipt_bytes is not None:
        try:
            reader = csv.DictReader(io.StringIO(receipt_bytes.decode("utf-8-sig")), strict=True)
            rows = list(reader)
            if (len(rows) != 1 or set(reader.fieldnames or []) != set(expected_values)
                    or len(reader.fieldnames) != 3 or None in rows[0]):
                raise ValueError
            value = compare(rows[0], tuple(expected_values))
        except (ValueError, csv.Error, UnicodeError):
            return "UNKNOWN", ["RECEIPT_FORMAT_UNVERIFIED"]
        if value == "CONFLICT":
            return "CONFLICT", ["RECEIPT_QUERY_OR_RESULT_HASH_MISMATCH"]
        if value != "MATCH":
            return "UNKNOWN", ["RECEIPT_IDENTIFIERS_INCOMPLETE"]
        matched = True
    if matched:
        return "MATCHED_USER_SUPPLIED", []
    return "UNKNOWN", ["QUERY_EVIDENCE_MISSING_OR_INCOMPLETE"]


def import_return(conn, rid, hid, body):
    handoff = handoff_row(conn,rid,hid)
    get_blob(handoff["manifest_sha256"])
    get_blob(handoff["manifest"]["sdf_sha256"])
    raw = decode(body.content_base64, 1_000_000)
    receipt = decode(body.receipt_base64, 16384) if body.receipt_base64 else None
    raw_sha = put_blob(raw)
    receipt_sha = put_blob(receipt) if receipt is not None else None
    key = digest([str(hid),raw_sha,receipt_sha,body.source_kind])
    if body.declared_query:
        key=digest([key,"USER_DECLARED_QUERY"])
    previous = conn.execute("""SELECT metadata FROM input_batches WHERE research_id=%s
        AND kind='CPU_FISHING_RETURN' AND content_sha256=%s""",(rid,key)).fetchone()
    if previous:
        return previous["metadata"]
    try:
        parsed = parse_discovery_csv(raw)
    except (ValueError,UnicodeError,csv.Error) as exc:
        code = str(exc)
        issues = [code if re.fullmatch("[A-Z_]{3,80}",code) else "FISHING_INVALID_CSV"]
        rows, status = [], "UNKNOWN"
    else:
        rows = parsed["records"]
        status,issues = binding(rows,receipt,handoff["manifest"],raw_sha)
        if (body.source_kind=="USER_SUPPLIED" and body.declared_query and not receipt and rows
                and status=="UNKNOWN" and issues==["QUERY_EVIDENCE_MISSING_OR_INCOMPLETE"]
                and not any(r["raw_record"].get(k) for r in rows for k in ("query_sdf_sha256","query_inchikey"))):
            status,issues="USER_DECLARED_QUERY",["NO_PROVIDER_QUERY_ATTESTATION"]
        if body.source_kind == "WORKFLOW_FIXTURE" and status != "CONFLICT":
            status,issues = "WORKFLOW_FIXTURE_BOUND", []
    canonical = conn.execute("SELECT payload FROM external_handoff_results WHERE handoff_id=%s",(hid,)).fetchone()
    if (canonical and body.source_kind == "USER_SUPPLIED" and status == "MATCHED_USER_SUPPLIED"
            and canonical["payload"]["source_sha256"] != raw_sha):
        status,issues = "CONFLICT", ["DIFFERENT_MATCHED_RETURN_ALREADY_REGISTERED"]
    records = [{k:r[k] for k in ("source_ordinal","model_pocket_identifier","score","target_accession_hint",
                                 "accession_status")} | {"source_rank": r["raw_record"].get("rank")} for r in rows]
    payload = {"handoff_id": str(hid), "version_id": handoff["manifest"]["version_id"], "filename": body.filename,
        "source_sha256": raw_sha, "receipt_sha256": receipt_sha, "source_kind": body.source_kind,
        "provenance": "REPLAYED" if body.source_kind == "USER_SUPPLIED" else body.source_kind,
        "binding_status": status, "row_count": len(records), "records": records, "issues": issues,
        "provider_attestation": "NOT_VERIFIED", "scientific_status":"TARGET_HYPOTHESES_ONLY_FIXTURE" if body.source_kind=="WORKFLOW_FIXTURE" else "TARGET_HYPOTHESES_ONLY"}
    attempt,_ = ticket(conn,rid,"CPU_FISHING_RETURN",key,payload)
    accepted = body.source_kind == "USER_SUPPLIED" and status == "MATCHED_USER_SUPPLIED"
    if accepted and not canonical:
        receipt_id = None
        if receipt_sha:
            saved,_ = ticket(conn,rid,"CPU_FISHING_RECEIPT",digest([str(hid),receipt_sha]),
                             {"handoff_id":str(hid),"sha256":receipt_sha})
            receipt_id = saved["id"]
        conn.execute("""INSERT INTO external_handoff_results(id,handoff_id,source_input_id,query_receipt_input_id,
            binding_sha256,payload) VALUES (%s,%s,%s,%s,%s,%s)""",
            (new_id(),hid,attempt["id"],receipt_id,digest(attempt),json_value(attempt)))
    if canonical or accepted:
        state = "RESULT_IMPORTED"
    elif body.source_kind == "SIMULATED":
        state = handoff["state"]
    else:
        state = "HOLD"
    version = handoff["version"] + 1
    conn.execute("UPDATE external_handoffs SET version=%s,state=%s,updated_at=now() WHERE id=%s",
                 (version,state,hid))
    conn.execute("""INSERT INTO external_handoff_events(handoff_id,version,state,kind,payload)
        VALUES (%s,%s,%s,'CPU_FISHING_FILE_IMPORTED',%s)""",
        (hid,version,state,json_value({"return_id":attempt["id"],"binding_status":status,"source_kind":body.source_kind})))
    return attempt


def download(raw, filename, mime):
    return Response(raw, media_type=mime, headers={"Content-Disposition":f'attachment; filename="{filename}"',
                    "Cache-Control":"no-store","X-Content-Type-Options":"nosniff","X-Content-SHA256":sha(raw)})


def protein_ranking(rows):
    hits = {}
    for n,item in enumerate(rows,1):
        token = re.match(r"^AF-([A-Z0-9]{6,10})-F\d+-",item.get("model_pocket_identifier",""))
        if not token:
            continue
        acc = token[1]
        group = hits.setdefault(acc,dict(accession=acc,rank=n,count=0,score=item["score"]))
        group["count"] += 1
    return list(hits.values())


def fishing_panel(conn,rid):
    from .cpu_references import records
    from .seed_consensus import load_groups
    from .m2_packages import available
    entries = [r for r in records(conn,rid,"CPU_FISHING_RETURN") if r["source_kind"]=="USER_SUPPLIED"
               and r["binding_status"] in ("MATCHED_USER_SUPPLIED","USER_DECLARED_QUERY")]
    if not entries:
        return None
    entry=entries[0]
    proteins=protein_ranking(entry["records"])
    annotations = {r["accession"]:r for r in records(conn,rid,"CPU_PROTEIN_ANNOTATION")}
    for item in proteins:
        item.update(annotations.get(item["accession"],{}))
    study,_,constructs=available(conn,rid)
    groups=load_groups(conn,rid)
    windows = []
    for c in constructs:
        if c.get("construct_role")=="OFF_TARGET" and c["type"]=="continuous region":
            windows.append(dict(accession=c["accession"],gene_symbol=c.get("gene_symbol"),
                 start=c["canonical_positions"][0],end=c["canonical_positions"][-1],construct_id=c["id"],
                 groups=[g for g in groups if g["construct_id"]==c["id"] and g["role"]=="OFF_TARGET"]))
    return dict(proteins=proteins,count=len(proteins),pockets=entry["row_count"],windows=windows,
                binding=entry["binding_status"],source_sha256=entry["source_sha256"],accession=study["target_accession"],
                in_top100=any(p["accession"]==study["target_accession"] and p["rank"]<=100 for p in proteins))


def annotate_proteins(db,rid,proteins):
    from .scientific_playbook import protein, feature_summary, advise_construct_window
    from concurrent.futures import ThreadPoolExecutor
    def lookup(item):
        try:
            info = feature_summary(protein(item["accession"]))
            try:
                info["advice"]=advise_construct_window(info)
            except HTTPException:
                info["advice"]=None
            with db.transaction() as c:
                ticket(c,rid,"CPU_PROTEIN_ANNOTATION",digest(info),info)
        except (HTTPException,KeyError,ValueError,TypeError):
            return
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lookup,proteins))


def router(db, mutate):
    api = APIRouter(prefix="/api/v1/researches/{rid}/cpu/fishing/handoffs")

    @api.get("")
    def listing(rid:UUID, version_id:UUID | None = None):
        with db.transaction() as conn:
            if version_id is not None:
                owned(conn, rid, version_id, "CPU_SCREEN")
            return {"items":summary(conn,rid,version_id=version_id)}

    @api.post("")
    async def create(rid:UUID, body:Parent, request:Request):
        return await mutate(request,lambda c:prepare(c,rid,body))

    @api.get("/proteins")
    def proteins(rid:UUID):
        with db.transaction() as conn:
            return {"panel":fishing_panel(conn,rid)}

    @api.post("/proteins/annotate")
    def annotate(rid:UUID,tasks:BackgroundTasks):
        with db.transaction() as conn:
            panel=fishing_panel(conn,rid)
            if not panel:
                raise HTTPException(404,"USER_SUPPLIED_FISHING_REQUIRED")
        targets=[r for r in panel["proteins"][:100] if not r.get("length")]
        tasks.add_task(annotate_proteins,db,rid,targets)
        return {"requested":len(targets)}

    @api.get("/subjects")
    def subjects(rid:UUID):
        from .cpu_molecule_library import catalog
        with db.transaction() as conn:
            return [item for item in catalog(conn,rid).values() if item["role"] in {"CANDIDATE","PARENT","DERIVATIVE"}
                    and item["grade"] in {"A","C"} and item.get("version_id") and item["identity_hash"]]

    @api.get("/{hid}/package")
    def package(rid:UUID,hid:UUID):
        with db.transaction() as conn:
            row = handoff_row(conn,rid,hid)
            stream = io.BytesIO()
            with ZipFile(stream,"w",ZIP_DEFLATED) as archive:
                archive.writestr("manifest.json",get_blob(row["manifest_sha256"]))
                archive.writestr("query.sdf",get_blob(row["manifest"]["sdf_sha256"]))
            return download(stream.getvalue(),"drugclip-handoff.zip","application/zip")

    @api.get("/{hid}/sdf")
    def sdf(rid:UUID,hid:UUID):
        with db.transaction() as conn:
            row = handoff_row(conn,rid,hid)
            return download(get_blob(row["manifest"]["sdf_sha256"]),f"query-{hid}.sdf","chemical/x-mdl-sdfile")

    @api.get("/{hid}/manifest")
    def manifest(rid:UUID,hid:UUID):
        with db.transaction() as conn:
            row = handoff_row(conn,rid,hid)
            return download(get_blob(row["manifest_sha256"]),f"manifest-{hid}.json","application/json")

    @api.post("/{hid}/returns")
    async def receive(rid:UUID,hid:UUID,body:ReturnFile,request:Request):
        return await mutate(request,lambda c:import_return(c,rid,hid,body))

    @api.get("/{hid}/returns/{return_id}/source")
    def source(rid:UUID,hid:UUID,return_id:UUID):
        with db.transaction() as conn:
            handoff_row(conn,rid,hid)
            attempt = owned(conn,rid,return_id,"CPU_FISHING_RETURN")
            if attempt["handoff_id"] != str(hid):
                raise HTTPException(404, "FISHING_RETURN_NOT_FOUND")
            return download(get_blob(attempt["source_sha256"]),f"return-{return_id}.csv","application/octet-stream")
    return api
