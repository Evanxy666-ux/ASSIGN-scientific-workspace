"""Research-scoped CPU intake. All published facts derive from immutable source bytes."""
import base64
import binascii
from collections import defaultdict
import csv
from decimal import Decimal, InvalidOperation
import io
import json
from pathlib import Path
import subprocess
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field
from .config import PROJECT, rdkit_command
from .cpu_storage import get_blob, put_blob, sha
from .db import json_value, new_id, serializable
from .models import StrictModel
from . import research_management
from ..scientific.contracts import digest

MAX_BYTES = 1_000_000
MAX_ROWS = 500


class Source(StrictModel):
    filename: str = Field(min_length=1, max_length=180, pattern=r'^[^\\/:*?"<>|\x00-\x1f]+$')
    kind: Literal["CSV", "SMILES", "SDF"]
    content_base64: str = Field(min_length=4, max_length=1_333_336)


class Columns(StrictModel):
    mol_id: str = "mol_id"
    smiles: str = "smiles"
    vina_docking_score: str | None = "vina_docking_score"
    drugclip_score: str | None = "drugclip_score"


class Screen(StrictModel):
    source_id: UUID
    threshold: Decimal | None = Field(default=None, allow_inf_nan=False)
    columns: Columns = Field(default_factory=Columns)


class UploadScreen(StrictModel):
    source: Source
    threshold: Decimal | None = Field(default=None, allow_inf_nan=False)
    columns: Columns = Field(default_factory=Columns)


class Selection(StrictModel):
    version_id: UUID
    identity_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    reason: str = Field(default="", max_length=1500)


class Edit(StrictModel):
    version_id: UUID
    identity_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    rule: Literal["TERMINAL_F_TO_CL", "TERMINAL_CL_TO_F", "ALCOHOL_OH_TO_F", "TERMINAL_F_TO_BR", "TERMINAL_CL_TO_BR", "TERMINAL_BR_TO_CL", "TERMINAL_BR_TO_F", "TERMINAL_F_TO_OH", "TERMINAL_CL_TO_OH", "AROMATIC_CH_TO_N"]
    origin: Literal["MANUAL", "RULE"]
    atom_index: int = Field(ge=0, le=1999, strict=True)


class Report(StrictModel):
    version_id: UUID


def chemistry(payload):
    try:
        proc = subprocess.run(rdkit_command("skill_agent_phase1_2.scientific.m1_chemistry"),
                              input=json.dumps(payload).encode(), cwd=PROJECT, capture_output=True,
                              timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        value = json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise HTTPException(409, "CPU_CHEMISTRY_UNAVAILABLE") from None
    if proc.returncode or value.get("error"):
        raise HTTPException(422, value.get("error") or "CHEMISTRY_INVALID_INPUT")
    return value


def ticket(conn, rid, kind, key, payload):
    """Use an existing input batch as an immutable, research-owned workflow record."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"{rid}/{kind}/{key}",))
    row = conn.execute("SELECT id,metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s ORDER BY created_at,id LIMIT 1",
                       (rid,kind,key)).fetchone()
    if row:
        return {**row["metadata"], "id": str(row["id"])}, False
    item = {**payload, "id": new_id()}
    conn.execute("INSERT INTO input_batches(id,research_id,kind,status,content_sha256,metadata) VALUES(%s,%s,%s,'REGISTERED',%s,%s)",
                 (item["id"],rid,kind,key,json_value(item)))
    return item, True


def owned(conn,rid,id_,kind):
    row = conn.execute("SELECT metadata FROM input_batches WHERE id=%s AND research_id=%s AND kind=%s",
                       (id_,rid,kind)).fetchone()
    if not row:
        raise HTTPException(404,"RESEARCH_RECORD_NOT_FOUND")
    return row["metadata"]


def source_rows(kind, raw):
    try:
        if kind == "SDF":
            parsed = chemistry({"op":"sdf","content_base64":base64.b64encode(raw).decode()})
            return ["mol_id","smiles"], parsed["rows"]
        text=raw.decode("utf-8-sig")
        if kind == "SMILES":
            rows=[]
            for i,line in enumerate(text.splitlines(),1):
                if not line.strip():
                    continue
                fields=line.split(None,1)
                rows.append({"mol_id":fields[1].strip() if len(fields)>1 else f"SMILES-{i}", "smiles":fields[0]})
            return ["mol_id","smiles"],rows
        reader=csv.reader(io.StringIO(text,newline=""),strict=True)
        headers=next(reader,[])
        if not headers or len(headers)>128 or len(set(headers))!=len(headers) or "__assign_error__" in headers or not all(h.strip() for h in headers):
            raise HTTPException(422,"CSV_INVALID_HEADERS")
        rows=[]
        for values in reader:
            if values:
                row=dict(zip(headers,values))
                if len(values)!=len(headers):
                    row["__assign_error__"]="CSV_ROW_SHAPE"
                rows.append(row)
                if len(rows)>MAX_ROWS:
                    raise HTTPException(422,"INPUT_ROW_LIMIT")
        return headers,rows
    except (UnicodeError,csv.Error):
        raise HTTPException(422,"INPUT_ENCODING_OR_FORMAT") from None


def add_source(conn,rid,body):
    research_management.lookup(conn,rid)
    try:
        raw=base64.b64decode(body.content_base64,validate=True)
    except (ValueError,binascii.Error):
        raise HTTPException(422,"INVALID_BASE64") from None
    if not 0<len(raw)<=MAX_BYTES:
        raise HTTPException(422,"SOURCE_SIZE_LIMIT")
    headers,rows=source_rows(body.kind,raw)
    if not 0<len(rows)<=MAX_ROWS:
        raise HTTPException(422,"INPUT_ROW_LIMIT")
    h=put_blob(raw)
    meta={"filename":body.filename,"kind":body.kind,"sha256":h,"headers":headers,"row_count":len(rows)}
    return ticket(conn,rid,"CPU_SOURCE",digest(meta),meta)[0]


def finite(value):
    if value is None or not str(value).strip():
        return None
    try:
        d=Decimal(str(value).strip())
        if d.is_finite():
            return d
    except InvalidOperation:
        pass
    raise ValueError("INVALID_SCORE")


def make_screen(conn,rid,body):
    src=owned(conn,rid,body.source_id,"CPU_SOURCE")
    headers,records=source_rows(src["kind"],get_blob(src["sha256"]))
    cols=body.columns if src["kind"]=="CSV" else Columns(vina_docking_score=None,drugclip_score=None)
    if cols.mol_id not in headers or cols.smiles not in headers or (body.threshold is not None and cols.vina_docking_score not in headers):
        raise HTTPException(422,"COLUMN_MAPPING_REQUIRED")
    mapped=[v for v in cols.model_dump().values() if v in headers]
    if len(set(mapped))!=len(mapped):
        raise HTTPException(422,"COLUMN_MAPPING_CONFLICT")
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(f"cpu-screen/{rid}",))
    smiles_set=set()
    rows=[]
    for i,r in enumerate(records,1):
        name=str(r.get(cols.mol_id) or "").strip()
        smiles=str(r.get(cols.smiles) or "").strip()
        error=r.get("__assign_error__") or (r.get("error") if src["kind"]=="SDF" else None)
        status="PENDING"
        try:
            vina=finite(r.get(cols.vina_docking_score))
            drugclip=finite(r.get(cols.drugclip_score))
            if body.threshold is not None:
                if vina is None:
                    error=error or "MISSING_VINA_SCORE"
                elif vina>=body.threshold:
                    status="EXCLUDED"
        except ValueError:
            vina=drugclip=None
            error=error or "INVALID_SCORE"
        if status!="EXCLUDED" and not (name and len(name)<=160 and smiles and len(smiles)<=10000):
            error=error or "MISSING_OR_INVALID_IDENTITY"
        row={"ordinal":i,"mol_id":name,"smiles":smiles,"vina":str(vina) if vina is not None else None,
             "drugclip":str(drugclip) if drugclip is not None else None,"error":error,"status":"INVALID" if error else status}
        if row["status"]=="PENDING":
            smiles_set.add(smiles)
        rows.append(row)
    profiles=chemistry({"op":"profiles","smiles":sorted(smiles_set)})
    seen=defaultdict(set)
    # Include aliases, not just representative names, from this study's earlier registrations.
    for record in conn.execute("SELECT sr.raw_record FROM source_records sr JOIN input_batches b ON sr.batch_id=b.id WHERE b.research_id=%s AND b.kind='CPU_SCREEN'",(rid,)):
        old=record["raw_record"]
        if old.get("identity_hash"):
            seen[old["mol_id"]].add(old["identity_hash"])
    for r in rows:
        if r["status"]=="PENDING":
            prof=profiles["profiles"][r["smiles"]]
            if prof.get("error"):
                r.update(status="INVALID",error=prof["error"])
            else:
                seen[r["mol_id"]].add(prof["identity"]["identity_hash"])
    candidates={}
    for r in rows:
        if r["status"]!="PENDING":
            continue
        if len(seen[r["mol_id"]])>1:
            r.update(status="INVALID",error="AMBIGUOUS_SOURCE_ID")
            continue
        prof=profiles["profiles"][r["smiles"]]
        h=prof["identity"]["identity_hash"]
        r.update(identity_hash=h,status="ALIAS" if h in candidates else "QUALIFIED")
        if h not in candidates:
            candidates[h]={**prof,"identity_hash":h,"mol_id":r["mol_id"],"smiles":r["smiles"],"aliases":[],
                           "provenance":"REAL_COMPUTED","method":"RDKIT_CPU","tool_version":profiles["version"],
                           "input_hash":src["sha256"],"scientific_status":"QUALIFIED"}
        if "artifact_hash" not in candidates[h]:
            method_evidence = {"tool": "RDKit", "version": profiles["version"], "input_sha256": src["sha256"],
                               "identity": prof["identity"], "descriptors": prof["descriptors"], "research_id": str(rid)}
            candidates[h]["artifact_hash"] = put_blob(json.dumps(method_evidence,sort_keys=True,ensure_ascii=False,allow_nan=False).encode())
        candidates[h]["aliases"].append(r["mol_id"])
    threshold=str(body.threshold.normalize()) if body.threshold is not None else None
    payload={"source_id":src["id"],"input_hash":src["sha256"],"threshold":threshold,"columns":cols.model_dump(),
             "rule_version":"cpu-screening-v1","rdkit_version":profiles["version"],"row_count":len(rows),
             "hit_count":sum(r["status"]!="EXCLUDED" and (body.threshold is None or r["vina"] is not None and Decimal(r["vina"])<body.threshold) for r in rows),
             "unique_count":len(candidates),"error_count":sum(r["status"]=="INVALID" for r in rows),
             "rows":rows,"candidates":list(candidates.values())}
    stored,fresh=ticket(conn,rid,"CPU_SCREEN",digest(payload),payload)
    if fresh:
        rep_ids=[]
        for row in rows:
            sid=new_id()
            conn.execute("INSERT INTO source_records(id,batch_id,ordinal,raw_record) VALUES (%s,%s,%s,%s)",(sid,stored["id"],row["ordinal"]-1,json_value(row)))
            if "identity_hash" not in row:
                continue
            h=row["identity_hash"];ident=candidates[h]["identity"]
            conn.execute("INSERT INTO chemical_entities(identity_hash,full_inchikey,identity) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",(h,ident["full_inchikey"],json_value(ident)))
            conn.execute("INSERT INTO source_chemical_bindings(source_record_id,identity_hash,status,detail) VALUES(%s,%s,'REGISTERED',%s)",(sid,h,json_value({"source_id":src["id"],"ordinal":row["ordinal"]})))
            if row["status"]=="QUALIFIED":
                mid=new_id()
                conn.execute("INSERT INTO molecules(id,batch_id,source_record_id,external_id,role,smiles,identity_status,identity) VALUES(%s,%s,%s,%s,'CANDIDATE',%s,'REGISTERED_AS_REPRESENTED',%s)",(mid,stored["id"],sid,row["mol_id"],row["smiles"],json_value(ident)))
                rep_ids.append(mid)
        conn.execute("INSERT INTO selection_sets(id,batch_id,policy,selected_ids) VALUES(%s,%s,%s,%s)",(new_id(),stored["id"],json_value({"version_id":stored["id"],"threshold":threshold}),json_value(rep_ids)))
    return stored


def current_candidate(conn,rid,body):
    version=owned(conn,rid,body.version_id,"CPU_SCREEN")
    for item in version["candidates"]:
        if item["identity_hash"]==body.identity_hash:
            return item
    raise HTTPException(422,"IDENTITY_NOT_IN_VERSION")


def workspace(conn,rid):
    research_management.lookup(conn,rid)
    result={k:[] for k in ("sources","versions","selections","derivatives","ai_derivatives","contacts","reports","admet_results","contact_comparisons","failures","derived_candidates","derived_candidate_sources")}
    result["demo"]=None
    kinds={"CPU_DERIVED_CANDIDATE":"derived_candidates","CPU_DERIVED_CANDIDATE_SOURCE":"derived_candidate_sources","CPU_FAILURE":"failures","CPU_SOURCE":"sources","CPU_SCREEN":"versions","CPU_SELECTION":"selections","CPU_EDIT":"derivatives","CPU_AI_EDIT":"ai_derivatives","CPU_CONTACTS":"contacts","CPU_REPORT":"reports","CPU_ADMET_RESULT":"admet_results","CPU_CONTACT_COMPARE":"contact_comparisons"}
    result["research_id"]=str(rid)
    for row in conn.execute("""
            SELECT b.kind,b.metadata,b.created_at,s.payload AS report_snapshot
            FROM input_batches b LEFT JOIN study_stage_reports s
              ON b.kind='CPU_REPORT' AND s.research_id=b.research_id AND s.snapshot_id=b.content_sha256
            WHERE b.research_id=%s AND b.kind=ANY(%s)
            ORDER BY b.created_at DESC,b.id DESC""", (rid,[*kinds,"CPU_DEMO"])):
        if row["kind"]=="CPU_DEMO":
            result["demo"]=row["metadata"]
        elif row["kind"] in kinds:
            record = row["metadata"]
            if row["kind"] == "CPU_REPORT":
                from .cpu_reports import report_summary
                record = {**record, "created_at": row["created_at"].isoformat(),
                          "summary": report_summary(row["report_snapshot"])}
            result[kinds[row["kind"]]].append(record)
    # Keep the overview lightweight even for handoffs with large returned CSVs.
    from .cpu_fishing import CONTRACT
    result["fishing_handoffs"] = conn.execute("""
        SELECT id::text, manifest->>'version_id' AS version_id, state
        FROM external_handoffs WHERE research_id=%s AND manifest->>'contract'=%s
        ORDER BY created_at DESC,id""", (rid, CONTRACT)).fetchall()
    result["fishing_returns"] = conn.execute("""
        SELECT id::text, metadata->>'version_id' AS version_id, metadata->>'mol_id' AS mol_id,
            metadata->>'provenance' AS provenance, metadata->>'source_sha256' AS source_sha256,
            metadata->>'binding_status' AS binding_status
        FROM input_batches WHERE research_id=%s AND kind='CPU_FISHING_RETURN'
        ORDER BY created_at DESC,id""", (rid,)).fetchall()
    from .m2_historical_assets import project as historical_assets
    result["historical_assets"] = historical_assets(conn,rid)
    from .cpu_guidance import lookup as guidance
    for failure in result["failures"]:
        failure["guidance"] = {lang:guidance(failure["reason"],lang) for lang in ("zh","en")}
    return result


def router(db,mutate):
    api=APIRouter(prefix="/api/v1/researches/{rid}/cpu")

    @api.get("/pipeline")
    def pipeline(rid: UUID):
        with db.transaction() as conn:
            research_management.lookup(conn, rid)
            kinds = {r["kind"]: r["n"] for r in conn.execute(
                "SELECT kind, count(*) AS n FROM input_batches WHERE research_id=%s GROUP BY kind", (rid,))}
            def total(*names):
                return sum(kinds.get(name, 0) for name in names)
            assistants = conn.execute("SELECT count(*) AS n FROM assistant_run WHERE study_id=%s AND status='COMPLETE'", (rid,)).fetchone()["n"]
            manuscript = total("CPU_MANUSCRIPT_REPORT")
            reports = manuscript + total("CPU_REPORT", "CPU_DISCOVERY_REPORT", "M2_OUTPUT_SNAPSHOT")
            steps = {
                "screening": total("CPU_SCREEN"),
                "references": total("CPU_REFERENCE_SEARCH", "CPU_REFERENCE_EVIDENCE", "CPU_PUBLIC_STRUCTURE"),
                "binding": total("M2_PREDICTION_RUN", "M2_CONTACT_RESULT", "CPU_POSE_METHOD_RESULT"),
                "fishing": total("CPU_FISHING_RETURN", "CPU_SELECTION"),
                "design": total("CPU_EDIT", "CPU_AI_EDIT", "CPU_ADMET_RESULT"),
                "reports": reports,
            }
            return {"research_id": str(rid), "steps": steps, "screenings": total("CPU_SCREEN"), "parents": total("CPU_SELECTION"),
                    "properties": total("CPU_ADMET_RESULT", "CPU_EDIT", "CPU_AI_EDIT", "CPU_FISHING_RETURN"),
                    "structures": total("CPU_CONTACTS", "M2_PREDICTION_RUN", "M2_CONTACT_RESULT", "CPU_POSE_METHOD_RESULT"),
                    "reports": assistants + reports}

    @api.get("/overview")
    def study_overview(rid: UUID):
        from .m21_study_views import overview
        with db.transaction() as c:
            return overview(c, rid)

    @api.get("/binding-predictions/optimization")
    def optimization_view(rid: UUID, snapshot_id: UUID | None = None):
        from .m21_study_views import optimization
        with db.transaction() as c:
            return optimization(c, rid, snapshot_id)

    @api.get("/workspace")
    def get_workspace(rid:UUID):
        with db.transaction() as c:
            return workspace(c,rid)

    @api.post("/sources")
    async def upload(rid:UUID,body:Source,request:Request):
        return await mutate(request,lambda c:add_source(c,rid,body))

    @api.post("/upload-screen")
    async def upload_screen(rid: UUID, body: UploadScreen, request: Request):
        def run(conn):
            source = add_source(conn, rid, body.source)
            screen = make_screen(conn, rid, Screen(source_id=source["id"], threshold=body.threshold, columns=body.columns))
            return {"source_id": source["id"], "version_id": screen["id"], "version": screen}
        return await mutate(request, run)

    @api.post("/screenings")
    async def screen(rid:UUID,body:Screen,request:Request):
        return await mutate(request,lambda c:make_screen(c,rid,body))

    @api.post("/selection")
    async def select(rid:UUID,body:Selection,request:Request):
        def save(c):
            current_candidate(c,rid,body)
            data=body.model_dump(mode="json")
            return ticket(c,rid,"CPU_SELECTION",digest(data),{**data,"method":"MANUAL"})[0]
        return await mutate(request,save)

    @api.post("/demo")
    async def demo(rid:UUID,body:StrictModel,request:Request):
        def save(c):
            research_management.lookup(c,rid)
            data={"provenance":"SIMULATED","method":"BUILT_IN_SYNTHETIC_EXAMPLE","predicted_ic50_like_nm":200,
                  "binder_probability":0.4,"scientific_status":"EXAMPLE_ONLY"}
            return ticket(c,rid,"CPU_DEMO",digest(data),data)[0]
        return await mutate(request,save)

    @api.post("/edits")
    async def edit(rid:UUID,body:Edit,request:Request):
        def save(c):
            parent=current_candidate(c,rid,body)
            chosen = c.execute("SELECT id FROM input_batches WHERE research_id=%s AND kind='CPU_SELECTION' AND metadata->>'version_id'=%s AND metadata->>'identity_hash'=%s LIMIT 1", (rid,str(body.version_id),body.identity_hash)).fetchone()
            if not chosen:
                raise HTTPException(409,"SELECT_PARENT_BEFORE_EDIT")
            receipt=chemistry({"op":"edit","smiles":parent["smiles"],"rule":body.rule,
                               "atom_index":body.atom_index,"origin":body.origin})
            if receipt["parent_identity_hash"]!=body.identity_hash:
                raise HTTPException(409,"PARENT_IDENTITY_DRIFT")
            child=receipt["child"]["identity"]
            c.execute("INSERT INTO chemical_entities(identity_hash,full_inchikey,identity) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",(child["identity_hash"],child["full_inchikey"],json_value(child)))
            registry,_=ticket(c,rid,"CPU_DERIVATIVE",child["identity_hash"],{"identity":child,"identity_hash":child["identity_hash"]})
            data={**receipt,**body.model_dump(mode="json"),"provenance":"REAL_COMPUTED","registered_child_id":registry["id"],
                  "source_hash":parent["input_hash"],"artifact_hash":put_blob(json.dumps(receipt,sort_keys=True).encode())}
            return ticket(c,rid,"CPU_EDIT",digest(data),data)[0]
        return await mutate(request,save)
    return api
