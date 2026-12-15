"""Bounded multi-arm SynCraft proposals. Every provider send retains its original budget fence."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import os
import re
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import Field

from . import cny_ledger, cpu_admet, cpu_research as research, cpu_syncraft_generation as single
from .cpu_molecule_library import catalog
from .cpu_references import records
from .cpu_storage import put_blob
from .db import json_value
from .models import StrictModel
from .security import COOKIE
from .seed_consensus import load_groups
from ..scientific.contracts import canonical_json, digest

CAMPAIGN = "CPU_SYNCRAFT_CAMPAIGN"
STEP = "CPU_SYNCRAFT_SLOT"
SUMMARY = "CPU_SYNCRAFT_SUMMARY"
ARMS = {
    "ARM_A_ANCHOR_K2": "Retain anchor pharmacophores. Local refinement, at most 2 mapped edits. Consider solubility and metabolic stability.",
    "ARM_B_ANCHOR_K5": "Preserve anchors. Explore linker or scaffold simplification in at most 5 mapped edits.",
    "ARM_C_EXPLORATORY": "Explore drug likeness, QED, synthetic accessibility and polar surface area.",
    "ARM_D_SIMPLIFICATION_AND_RULES": "Simplify the parent, reducing mass, branching or ring complexity.",
}


class Campaign(StrictModel):
    version_id: UUID
    identity_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    total_slots: int = Field(default=38, ge=10, le=50, strict=True)
    objective: str = Field(min_length=1,max_length=360)
    anchor_residues: list[int] = Field(default_factory=list, max_length=100)


def slots(n):
    limits = [round(n*x/38) for x in (12,24,32,38)]
    return [(i,next(a for a,limit in zip(ARMS,limits) if i<=limit)) for i in range(1,n+1)]


def shortlist(items):
    chosen = []
    for row in items:
        if row["qc"]["status"] != "PASS" or not row.get("admet"):
            continue
        metrics = row["admet"]
        if not all(type(metrics.get(k)) in (float,int) for k in ("HIA_Hou","hERG","DILI","CYP3A4_Veith")):
            continue
        qc = row["qc"]
        score = (qc["qed"] + (10-qc["sa"])/9 + metrics["HIA_Hou"] - metrics["hERG"]
                 - metrics["DILI"] - metrics["CYP3A4_Veith"] - int(qc["pains"]))
        row["score"] = round(score,5)
        row["basis"] = "ETKDGv3 · QED + SA + HIA − hERG − DILI − CYP3A4 − PAINS"
        chosen.append(row)
    chosen.sort(key=lambda r:(-r["score"], r["full_inchikey"]))
    return [r["id"] for r in chosen[:8]]


def fallback(conn, rid, body, parent, site, receipt=None):
    receipt = receipt or research.chemistry(dict(op="edit", smiles=parent["smiles"], origin="RULE",
                                      rule=site["rule"], atom_index=site["atom_index"]))
    if receipt["parent_identity_hash"] != body.identity_hash:
        raise ValueError("PARENT_DRIFT")
    identity = receipt["child"]["identity"]
    conn.execute("INSERT INTO chemical_entities(identity_hash,full_inchikey,identity) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                 (identity["identity_hash"],identity["full_inchikey"],json_value(identity)))
    child, new = research.ticket(conn,rid,"CPU_DERIVATIVE",identity["identity_hash"],
                                 {"identity":identity,"identity_hash":identity["identity_hash"]})
    data = dict(receipt, version_id=str(body.version_id), identity_hash=body.identity_hash,
                source_hash=parent["input_hash"], registered_child_id=child["id"], origin="RULE",
                rule=site["rule"], atom_index=site["atom_index"], provenance="REAL_COMPUTED",
                artifact_hash=put_blob(canonical_json(receipt).encode()))
    research.ticket(conn,rid,"CPU_EDIT",digest(data),data)
    return {"status":"ACCEPTED" if new else "DUPLICATE","derivative_id":child["id"]}


def execute(db, rid, body, campaign, parent, send, sid):
    cid = campaign["id"]
    def propose(i, arm):
        result = {"campaign_id":cid,"slot":i,"arm":arm,"status":"FAILED"}
        try:
            sites = parent.get("edit_sites") or []
            if not sites:
                sites = parent.get("local_sites") or []
            if i > body.total_slots-3 and sites:
                with db.transaction() as conn:
                    result.update(fallback(conn,rid,body,parent,sites[(body.total_slots-i)%len(sites)]))
            else:
                anchors = campaign["anchor_residues"] if arm.startswith(("ARM_A","ARM_B")) else []
                prompt = (f"{body.objective}\n{ARMS[arm]} Consensus positions {anchors}. "
                          f"Independent proposal {i}/{body.total_slots}. "
                          f"Focus on a distinct eligible site, variation {i}.")
                request = single.Generate(version_id=body.version_id,identity_hash=body.identity_hash,objective=prompt)
                response = send(rid,request,sid,digest([cid,i]),"syncraft/campaign/"+cid)
                result["generation_id"] = response["id"]
                result["status"] = response["status"]
                for proposal in response.get("proposals",[]):
                    result.update({k:proposal.get(k) for k in ("derivative_id","status","reason")})
        except (ValueError, HTTPException, KeyError):
            result["reason"] = "PROPOSAL_UNAVAILABLE"
        with db.transaction() as conn:
            return research.ticket(conn,rid,STEP,digest([cid,i]),result)[0]

    final = dict(campaign_id=cid, status="FAILED", items=[], top8=[])
    try:
        if not parent.get("edit_sites"):
            parent["local_sites"] = research.chemistry({"op":"profiles","smiles":[parent["smiles"]]})["profiles"][parent["smiles"]].get("edit_sites",[])
        with ThreadPoolExecutor(max_workers=4) as pool:
            tasks = [pool.submit(propose,i,arm) for i,arm in slots(body.total_slots)]
            steps = [f.result() for f in as_completed(tasks)]
        with db.transaction() as conn:
            molecules = catalog(conn,rid)
        seen = set(campaign["prior_keys"])
        items = final["items"]
        for step in sorted(steps,key=lambda r:r["slot"]):
            row = molecules.get(step.get("derivative_id"))
            if not row or row["full_inchikey"] in seen or row.get("parent_identity_hash") != body.identity_hash:
                continue
            seen.add(row["full_inchikey"])
            items.append(dict(id=row["id"],name=row["name"],full_inchikey=row["full_inchikey"],
                              identity_hash=row["identity_hash"],arm=step["arm"],slot=step["slot"],qc={"status":"PENDING"}))
        def progress(stage):
            with db.transaction() as conn:
                research.ticket(conn,rid,"CPU_SYNCRAFT_PROGRESS",digest([cid,stage]),dict(campaign_id=cid,stage=stage,items=items))
        progress("GEOMETRY")
        for start in range(0,len(items),6):
            batch = items[start:start+6]
            quality = research.chemistry({"op":"campaign_quality",
                "items":{r["full_inchikey"]:molecules[r["id"]]["smiles"] for r in batch}})["results"]
            for row in batch:
                qc = quality[row["full_inchikey"]]
                if "sdf" in qc:
                    qc["sdf_sha256"] = put_blob(qc.pop("sdf").encode())
                row["qc"] = qc
            progress("GEOMETRY_"+str(start))
        qualified = {r["identity_hash"]:r for r in items if r["qc"]["status"]=="PASS"}
        for start in range(0,len(qualified),20):
            with db.transaction() as conn:
                summary = cpu_admet.predict_batch(conn,rid,cpu_admet.BatchPrediction(version_id=body.version_id,
                    identity_hashes=list(qualified)[start:start+20],include_derivatives=True))
            for doc in summary["results"]:
                row = qualified[doc["identity_hash"]]
                row["admet"] = {e["endpoint_id"]:e.get("value") for e in doc["endpoints"]}
                row["admet_sha256"] = doc["source_sha256"]
            progress("ADMET_"+str(start))
        chosen = shortlist(items)
        complete = len(chosen)==8 and all(len(r.get("admet", {}))==41 for r in qualified.values())
        final.update(status="COMPLETED" if complete else "PARTIAL",top8=chosen,
                     reason=None if complete else "EIGHT_UNIQUE_DESIGNS_AND_COMPLETE_ADMET_REQUIRED")
    except Exception:
        final["reason"] = "LOCAL_CAMPAIGN_REVIEW_REQUIRED"
    with db.transaction() as conn:
        research.ticket(conn,rid,SUMMARY,digest(cid),final)


def campaign_costs(steps,costs):
    unresolved = {str(s["generation_id"]) for s in steps if s["status"]=="UNKNOWN" and s.get("generation_id")}
    charged = holds = 0
    for call in costs:
        if call["state"] in cny_ledger.OPEN:
            unresolved.add(str(call["run_or_generation_id"]))
            holds += call["charged_micro_cny"]
        elif call["state"] in ("ACCOUNTED","ACCOUNTED_UPPER"):
            charged += call["charged_micro_cny"]
    return charged, holds, len(unresolved)


RULE_START = "CPU_SYNCRAFT_LOCAL_START"
RULE_FINISH = "CPU_SYNCRAFT_LOCAL_RESULT"


class LocalRecovery(StrictModel):
    campaign_id: UUID


def rejected_slots(steps, costs):
    """Only billed, rejected proposals can be replaced. Never reuse an unresolved slot."""
    states = {str(c["run_or_generation_id"]): c["state"] for c in costs}
    return sorted((s for s in steps if s["status"] == "REJECTED" and
                   states.get(str(s.get("generation_id"))) == "ACCOUNTED"),
                  key=lambda s: (not s["arm"].startswith("ARM_D_"), s["slot"]))


def local_candidates(conn, rid, campaign, items, rejected):
    body = Campaign(**{k: campaign[k] for k in Campaign.model_fields})
    parent = research.current_candidate(conn, rid, body)
    known = set(campaign["prior_keys"]) | {m["full_inchikey"] for m in catalog(conn, rid).values()}
    sites = parent.get("edit_sites") or research.chemistry(
        {"op":"profiles","smiles":[parent["smiles"]]})["profiles"][parent["smiles"]]["edit_sites"]
    supplements = []
    for site in sites:
        if len(supplements) >= min(20, len(rejected)):
            break
        try:
            edit = research.chemistry(dict(op="edit", smiles=parent["smiles"], origin="RULE",
                                            rule=site["rule"], atom_index=site["atom_index"]))
        except (HTTPException, ValueError):
            continue
        key = edit["child"]["identity"]["full_inchikey"]
        if key in known:
            continue
        slot = rejected[len(supplements)]
        result = fallback(conn, rid, body, parent, site, edit)
        if result["status"] != "ACCEPTED":
            raise ValueError("DERIVATIVE_COLLISION")
        known.add(key)
        supplements.append(dict(id=result["derivative_id"], full_inchikey=key, slot=slot["slot"],
                                original_arm=slot["arm"], original_step=slot["id"], origin="LOCAL_RULE",
                                rule=site["rule"], atom_index=site["atom_index"], arm="ARM_D_SIMPLIFICATION_AND_RULES"))
    molecules = catalog(conn, rid)
    for item in supplements:
        row = molecules[item["id"]]
        if (row["role"] != "DERIVATIVE" or row.get("version_id") != campaign["version_id"] or
                row.get("parent_identity_hash") != body.identity_hash or row["full_inchikey"] != item["full_inchikey"]):
            raise ValueError("LOCAL_RULE_LINEAGE_DRIFT")
        item.update(name=row["name"], identity_hash=row["identity_hash"])
    for start in range(0,len(supplements),6):
        batch = supplements[start:start+6]
        checks = research.chemistry({"op":"campaign_quality",
            "items":{i["full_inchikey"]:molecules[i["id"]]["smiles"] for i in batch}})["results"]
        for item in batch:
            qc = checks[item["full_inchikey"]]
            if "sdf" in qc:
                qc["sdf_sha256"] = put_blob(qc.pop("sdf").encode())
            item["qc"] = qc
    items.extend(supplements)
    qualified = {r["identity_hash"]:r for r in items if r["qc"]["status"]=="PASS"}
    if len(qualified)<8 or len(qualified)!=sum(r["qc"]["status"]=="PASS" for r in items):
        raise ValueError("INSUFFICIENT_UNIQUE_GEOMETRY")
    for start in range(0,len(qualified),20):
        selected = list(qualified)[start:start+20]
        docs = cpu_admet.predict_batch(conn,rid,cpu_admet.BatchPrediction(
            version_id=body.version_id,identity_hashes=selected,include_derivatives=True))["results"]
        if {d["identity_hash"] for d in docs}!=set(selected):
            raise ValueError("BATCH_INCOMPLETE")
        for doc in docs:
            row = qualified[doc["identity_hash"]]
            if row.get("admet_sha256",doc["source_sha256"])!=doc["source_sha256"]:
                raise ValueError("ADMET_SOURCE_DRIFT")
            row["admet"] = {e["endpoint_id"]:e.get("value") for e in doc["endpoints"]}
            row["admet_sha256"] = doc["source_sha256"]
    chosen = shortlist(items)
    if len(set(chosen))!=8 or any(len(row["admet"])!=41 or not row["qc"].get("sdf_sha256") for row in qualified.values()):
        raise ValueError("INCOMPLETE_LOCAL_SHORTLIST")
    return dict(items=items, top8=chosen, supplemental=len(supplements), status="COMPLETED")


def recover_local(db, rid, campaign, claim):
    cid = campaign["id"]
    with db.transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(f"{rid}/rules/{cid}",))
        if any(x["campaign_id"]==cid for x in records(conn,rid,RULE_FINISH)):
            return
        try:
            with conn.transaction():
                summary = next(s for s in records(conn,rid,SUMMARY) if s["id"]==claim["summary_id"] and s["campaign_id"]==cid)
                result = local_candidates(conn,rid,campaign,summary["items"],claim["rejected"])
        except Exception as exc:
            # No partial set is published. The original summary and the provider fence never change.
            reason = str(exc) if isinstance(exc,ValueError) and re.fullmatch("[A-Z_]{4,64}",str(exc)) else "LOCAL_REVIEW_REQUIRED"
            result = dict(status="FAILED",reason=reason)
        research.ticket(conn,rid,RULE_FINISH,digest(cid),dict(result,campaign_id=cid,claim_id=claim["id"]))


def view(conn,rid,campaign):
    cid = campaign["id"]
    def entries(kind):
        return [r for r in records(conn,rid,kind) if r["campaign_id"]==cid]
    steps = entries(STEP)
    summary = next(iter(entries(SUMMARY)),None)
    current = summary or next(iter(entries("CPU_SYNCRAFT_PROGRESS")), {})
    claim = next(iter(entries(RULE_START)),None)
    recovered = next(iter(entries(RULE_FINISH)),None)
    if claim and not recovered:
        current = {**current,"status":"RUNNING","stage":"LOCAL_RULE_QC_ADMET"}
    elif recovered and recovered["status"]=="COMPLETED":
        current = recovered
    elif recovered:
        current = {**current,"reason":recovered["reason"]}
    items = current.get("items",[])
    ids = [UUID(s["generation_id"]) for s in steps if s.get("generation_id")]
    costs = conn.execute("""SELECT run_or_generation_id, state, charged_micro_cny FROM cny_provider_call
                  WHERE study_id=%s AND purpose='SYNCRAFT_AI_EDIT' AND run_or_generation_id=ANY(%s)""",(rid,ids)).fetchall()
    charged, holds, unknown = campaign_costs(steps,costs)
    return {**{k:v for k,v in campaign.items() if k!="prior_keys"}, "items":items, "top8":current.get("top8",[]),
            "status":current.get("status","RUNNING"),"stage":current.get("stage"),"done":len(steps),
            "local_recovery":(recovered["status"] if recovered else "RUNNING") if claim else None,
            "can_recover":bool(not claim and summary and summary["status"]=="PARTIAL" and
                               len(steps)==campaign["total_slots"] and len(current["top8"])<8 and rejected_slots(steps,costs)),
            "supplemental":current.get("supplemental",0),
            "valid":sum(s["status"] in ("ACCEPTED","DUPLICATE") for s in steps)+current.get("supplemental",0),
            "arm_progress":dict(Counter(s["arm"] for s in steps)), "geometry":sum(r["qc"]["status"]=="PASS" for r in items),
            "admet":sum(bool(r.get("admet")) for r in items),"charged_cny":charged/1e6,"held_cny":holds/1e6,
            "unknown":unknown,"reason":current.get("reason"),
            "qualification":"LOCAL_HEURISTIC_NOT_EXPERIMENTAL_ACTIVITY"}


def latest(conn,rid):
    rows = records(conn,rid,CAMPAIGN)
    return view(conn,rid,rows[0]) if rows else None


def router(db,vault,send):
    api = APIRouter(prefix="/api/v1/researches/{rid}/cpu/syncraft/campaigns")

    @api.post("")
    def create(rid: UUID, body: Campaign, request: Request, tasks: BackgroundTasks):
        sid = request.cookies.get(COOKIE)
        if os.getenv("ASSIGN_AGENT_AUTH_MODE")!="local-byok" or not vault.status(sid)["configured"]:
            raise HTTPException(409,"BYOK_KEY_AND_CNY_LEDGER_REQUIRED")
        if re.search(r"(?i)\b(?:sk-|bearer\s+|ssh-|https?://)",body.objective):
            raise HTTPException(422,"INVALID_OBJECTIVE")
        with db.transaction() as conn:
            parent = research.current_candidate(conn,rid,body)
            data = body.model_dump(mode="json")
            if not conn.execute("""SELECT 1 FROM input_batches WHERE research_id=%s AND kind='CPU_SELECTION'
                    AND metadata->>'version_id'=%s AND metadata->>'identity_hash'=%s""",
                    (rid,str(body.version_id),body.identity_hash)).fetchone():
                raise HTTPException(409,"SELECT_PARENT_BEFORE_EDIT")
            library = catalog(conn,rid)
            mid = f"screen:{body.version_id}:{body.identity_hash}"
            group = next((r for r in load_groups(conn,rid,library) if r["molecule_id"]==mid
                          and r["protocol"]=="D2" and r["role"]=="PRIMARY_TARGET" and r["total"]==5
                          and r["contact_n"]==r["stereo_pass"]==r["n"]==5 and r["frozen_msa_sha256"]),None)
            if not group or not group["consensus"] or (body.anchor_residues and sorted(body.anchor_residues)!=group["consensus"]):
                raise HTTPException(409,"PRIMARY_D2_CONSENSUS_REQUIRED")
            data.update(anchor_residues=group["consensus"],construct_id=group["construct_id"],
                        frozen_msa_sha256=group["frozen_msa_sha256"])
            campaign, new = research.ticket(conn,rid,CAMPAIGN,digest(data),dict(data,
                   prior_keys=sorted({r["full_inchikey"] for r in library.values() if r.get("full_inchikey")}),
                   created_at=datetime.now(timezone.utc).isoformat()))
            if new:
                tasks.add_task(execute,db,rid,body,campaign,parent,send,sid)
            return view(conn,rid,campaign)

    @api.get("")
    def listing(rid: UUID):
        with db.transaction() as conn:
            research.research_management.lookup(conn,rid)
            return {"campaign":latest(conn,rid)}

    @api.post("/local-recovery")
    def recover(rid: UUID, body: LocalRecovery, tasks: BackgroundTasks):
        with db.transaction() as conn:
            campaign = research.owned(conn,rid,body.campaign_id,CAMPAIGN)
            cid = campaign["id"]
            current = view(conn,rid,campaign)
            if current["local_recovery"]:
                return current
            if not current["can_recover"]:
                raise HTTPException(409,"NO_REJECTED_SLOTS_TO_RECOVER")
            summary = next(s for s in records(conn,rid,SUMMARY) if s["campaign_id"]==cid)
            steps = [s for s in records(conn,rid,STEP) if s["campaign_id"]==cid]
            costs = conn.execute("""SELECT run_or_generation_id,state FROM cny_provider_call
                         WHERE study_id=%s AND purpose='SYNCRAFT_AI_EDIT' AND run_or_generation_id=ANY(%s)""",
                         (rid,[UUID(s["generation_id"]) for s in steps if s.get("generation_id")])).fetchall()
            allowed = rejected_slots(steps,costs)
            if not allowed or len({s["slot"] for s in steps})!=campaign["total_slots"]:
                raise HTTPException(409,"RECOVERY_SCOPE_MISMATCH")
            claim, new = research.ticket(conn,rid,RULE_START,digest(cid),
                dict(campaign_id=cid,summary_id=summary["id"],rejected=allowed))
            if new:
                tasks.add_task(recover_local,db,rid,campaign,claim)
            return view(conn,rid,campaign)

    @api.get("/{cid}")
    def detail(rid: UUID, cid: UUID):
        with db.transaction() as conn:
            return view(conn,rid,research.owned(conn,rid,cid,CAMPAIGN))
    return api
