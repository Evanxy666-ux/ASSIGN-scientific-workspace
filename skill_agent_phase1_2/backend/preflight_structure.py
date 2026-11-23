"""Research-owned coordinate selection for an unsigned canonical-target draft."""
import hashlib
import json
import re
from math import isfinite
from dataclasses import replace
from uuid import UUID
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request as URLRequest, build_opener

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .artifacts import verified_bytes
from .external_handoffs import Strict
from .prospective_inputs import source_run
from .preflight_materials import _deployment_protocol, _store, captured_target
from ..scientific.contracts import canonical_json, digest
from ..scientific.construct_planner import plan_construct
from ..scientific.preflight_target import target_options
from ..scientific.protein_target_resolution import _coordinates, _uniprot
from ..scientific.residue_mapping import build_mapping


class StructureQuery(Strict):
    revision: str = Field(pattern="^[0-9a-f]{64}$")
    pdb_id: str = Field(pattern="^[0-9][A-Z0-9]{3}$")


class Decision(StructureQuery):
    structure_id: UUID
    chain: str = Field(pattern="^[A-Za-z0-9]$")
    binding_region: list[int] = Field(min_length=1, max_length=2048)
    reference_ligand: str = Field(min_length=1, max_length=100)
    rationale: str = Field(min_length=1, max_length=1200)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("COORDINATE_REDIRECT_DENIED")


def _inputs(conn, rid, body):
    from .scientific_preflight import latest, _lock_study
    target = _lock_study(conn, rid)["target_accession"]
    task = latest(conn, rid)
    if not task or task["parameters"]["revision"] != body.revision:
        raise HTTPException(409, "PREPARATION_REVISION_CHANGED")
    pin = captured_target(conn,rid,target)
    if not pin:
        raise HTTPException(409, "VERIFIED_UNIPROT_CAPTURE_REQUIRED")
    row = conn.execute("SELECT * FROM artifacts WHERE id=%s AND sha256=%s",(pin["artifact_id"],pin["sha256"])).fetchone()
    raw = verified_bytes(row)
    options = target_options(json.loads(raw), target)
    hit = next((s for s in options["structures"] if s["source"] == "PDB" and s["id"] == body.pdb_id), None)
    if hit is None:
        raise HTTPException(409, "PDB_NOT_IN_STUDY_TARGET_EVIDENCE")
    return target, row, raw, options, hit


def _download(url):
    try:
        opener = build_opener(ProxyHandler({}), NoRedirect())
        with opener.open(URLRequest(url, headers={"Accept": "text/plain"}), timeout=15) as response:
            if response.status != 200 or response.geturl() != url:
                raise ValueError()
            coords = response.read(6_000_001)
        if len(coords) > 6_000_000:
            raise ValueError()
        return coords
    except (OSError, ValueError):
        raise HTTPException(409, "PUBLIC_COORDINATES_UNAVAILABLE") from None


def _capture(conn, rid, body):
    target, _, raw_entry, options, hit = _inputs(conn, rid, body)
    url = f"https://files.rcsb.org/download/{body.pdb_id}.pdb"
    prior = conn.execute("""SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id WHERE
        r.research_id=%s AND r.recipe='PROSPECTIVE_INPUT' AND r.parameters->>'role'='structure'
        AND r.parameters->>'provenance'=%s AND a.kind='PROSPECTIVE_SCIENTIFIC_INPUT'
        AND EXISTS(SELECT 1 FROM events e WHERE e.run_id=r.id AND e.kind='RCSB_COORDINATES_CAPTURED'
          AND e.payload->>'artifact_id'=a.id::text AND e.payload->>'sha256'=a.sha256) ORDER BY a.id""", (rid, url)).fetchall()
    if len(prior) > 1:
        raise HTTPException(409, "STRUCTURE_SOURCE_REVISION_AMBIGUOUS")
    if prior:
        coords = verified_bytes(prior[0])
    else:
        coords = _download(url)
    try:
        text = coords.decode("ascii")
        header = next(line for line in text.splitlines() if line.startswith("HEADER"))
        if header[62:66].strip() != body.pdb_id:
            raise ValueError()
        residues = _coordinates(coords)
    except (ValueError, StopIteration, KeyError):
        raise HTTPException(409, "PDB_COORDINATE_IDENTITY_UNRESOLVED") from None
    sequence = json.loads(raw_entry)["sequence"]["value"]
    chains = {}
    allowed_chains = {}
    for interval in (hit.get("chain_coverage") or "").split(","):
        match = re.fullmatch(r"\s*([A-Za-z0-9/]+)\s*=\s*(\d+)\s*-\s*(\d+)\s*",interval)
        if match:
            lo,hi = int(match[2]),int(match[3])
            if 1 <= lo <= hi <= len(sequence):
                for chain in match[1].split("/"):
                    allowed_chains.setdefault(chain,[]).append([lo,hi])
    try:
        alpha_carbons = {(line[21:22],int(line[22:26])) for line in text.splitlines()
                         if line.startswith("ATOM  ") and line[12:16].strip()=="CA" and line[16:17] in (" ","A")
                         and not line[26:27].strip() and all(isfinite(float(line[i:i+8])) for i in (30,38,46))}
    except ValueError:
        raise HTTPException(409,"PDB_COORDINATE_RECORD_INVALID") from None
    for (chain, number, insertion), item in residues.items():
        if chain not in allowed_chains:
            continue
        pos = int(number)
        side = chains.setdefault(chain, {"canonical_positions": [], "unmapped": 0,
                                        "outside_canonical": 0, "coverage":allowed_chains[chain]})
        if not 1 <= pos <= len(sequence):
            side["outside_canonical"] += 1
        elif insertion or sequence[pos-1] != item["aa"]:
            side["unmapped"] += 1
        elif (chain,pos) in alpha_carbons and any(lo<=pos<=hi for lo,hi in allowed_chains[chain]):
            side["canonical_positions"].append(pos)
    ligands = sorted({line[17:20].strip() for line in text.splitlines() if line.startswith("HETATM")
                      and line[17:20].strip() not in {"HOH", "DOD"}})
    pin = _store(conn, rid, "structure", coords, url)
    if not prior:
        from .db import event
        row=conn.execute("SELECT run_id FROM artifacts WHERE id=%s",(pin["artifact_id"],)).fetchone()
        event(conn,row["run_id"],"RCSB_COORDINATES_CAPTURED",{**pin,"source_url":url})
    return {"structure": pin, "pdb_id": body.pdb_id, "target": target, "chains": chains,
            "title": " ".join(line[10:].strip() for line in text.splitlines() if line.startswith("TITLE ")),
            "hetero_components": ligands, "binding_annotations": [f for f in options["features"] if f["type"] == "Binding site"]}


def current_decision(conn, rid, revision):
    row = conn.execute("""SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id WHERE r.research_id=%s
        AND r.recipe='PROSPECTIVE_INPUT' AND r.parameters->>'role'='structural_decision'
        AND r.parameters->>'provenance'=%s AND a.kind='PREFLIGHT_STRUCTURE_DECISION'""", (rid, revision)).fetchall()
    if len(row) > 1:
        raise HTTPException(409, "STRUCTURE_DECISION_CONFLICT")
    return json.loads(verified_bytes(row[0])) if row else None


def assess_registered_structures(conn, rid, revision, options):
    """Prepare public evidence before requesting a researcher's receptor decision."""
    candidates = [ref for ref in options["structures"] if ref["source"]=="PDB" and ref["chain_coverage"]]
    assessed = []
    for ref in sorted(candidates,key=lambda item:item["id"])[:3]:
        query=StructureQuery(revision=revision,pdb_id=ref["id"])
        try:
            record=_capture(conn,rid,query)
        except HTTPException as exc:
            if exc.status_code!=409:
                raise
            assessed.append({"pdb_id":ref["id"],"qualification":exc.detail})
            continue
        named_sites=[f for f in record["binding_annotations"] if f["start"]==f["end"] and f.get("ligand")]
        sites=sorted({f["start"] for f in named_sites})
        eligible=[name for name,chain in record["chains"].items() if sites and not chain["unmapped"]
                  and set(sites)<=set(chain["canonical_positions"])]
        assessed.append({"pdb_id":ref["id"],"structure":record["structure"],"title":record["title"],
                         "eligible_chains":eligible,"binding_positions":sites,"components":record["hetero_components"],
                         "qualification":"EXPERIMENTAL_COORDINATE_EVIDENCE"})
        ligands={f["ligand"] for f in named_sites}
        if (len(candidates)==1 and len(eligible)==1 and len(ligands)==1 and not options["transmembrane"]
                and len(named_sites)==len(record["binding_annotations"])):
            suggestion=Decision(**query.model_dump(), structure_id=record["structure"]["artifact_id"],chain=eligible[0],
                binding_region=sites,reference_ligand=next(iter(ligands)),
                rationale="Unique registered experimental structure and chain covering all exact UniProt annotations for one reference ligand. Full canonical sequence proposed for independent review.")
            _decide(conn,rid,suggestion)
            return assessed,True
    return assessed,False


def reviewed_representation(proposal):
    # The mapping commits to the eventual exact bytes. Only signed-review
    # admission can register those bytes as an approved construct.
    pending = [{"failure_class":"CONSTRUCT_UNSUPPORTED","message":"Construct plan approval not recorded"}]
    if (proposal.get("approved") is not False or proposal.get("scientific_status") != "HOLD"
            or proposal.get("issues") != pending or proposal.get("classification") != "B"):
        raise HTTPException(409,"CONSTRUCT_HAS_UNRESOLVED_SCIENTIFIC_ISSUES")
    return {**proposal, "issues":[], "approved":True, "scientific_status":"ELIGIBLE"}


def promotion_binding(conn, rid, draft):
    """Resolve only a proposal matching the independently reviewed frozen mapping."""
    rows = conn.execute("""SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE r.research_id=%s AND a.kind='PREFLIGHT_STRUCTURE_DECISION'""",(rid,)).fetchall()
    for row in rows:
        choice = json.loads(verified_bytes(row))
        pins = choice["source_bindings"]
        if pins["mapping"] != draft["source_bindings"]["mapping"]:
            continue
        if any(pins[role] != draft["source_bindings"][role] for role in ("uniprot","structure")):
            raise HTTPException(409,"REVIEW_SOURCES_DIFFER_FROM_CONSTRUCT_PROPOSAL")
        pin = pins["construct"]
        source = conn.execute("""SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id WHERE
            a.id=%s AND r.research_id=%s AND r.parameters->>'role'='construct' AND a.sha256=%s""",
            (pin["artifact_id"],rid,pin["sha256"])).fetchone()
        if not source:
            raise HTTPException(409,"UNSIGNED_CONSTRUCT_EVIDENCE_MISSING")
        qualified = reviewed_representation(json.loads(verified_bytes(source)))
        if digest(qualified) != draft["construct_sha256"] or qualified["policy_sha256"] != pins["native_policy"]["sha256"]:
            raise HTTPException(409,"CONSTRUCT_REVIEW_DIGEST_CHANGED")
        return {"proposal":pin,"reviewed_sha256":digest(qualified),"native_policy":pins["native_policy"]}, qualified
    return None, None


def _decide(conn, rid, body):
    from .artifacts import register
    from .config import PLATFORM_ROOT
    from .prospective_inputs import store_bytes
    from .scientific_preflight import recheck_materials
    from ..run_paths import guarded
    target, entry, raw, options, _ = _inputs(conn, rid, body)
    prior = current_decision(conn, rid, body.revision)
    if prior:
        if prior["request"] != body.model_dump(mode="json"):
            raise HTTPException(409, "FROZEN_STRUCTURE_DECISION_REQUIRES_NEW_REVISION")
        return {"status":"DRAFT_MATERIAL_REGISTERED","execution_authorized":False}
    coordinates = _capture(conn, rid, body)
    chain = coordinates["chains"].get(body.chain)
    region = sorted(set(body.binding_region))
    if (str(body.structure_id) != coordinates["structure"]["artifact_id"] or not chain or chain["unmapped"]
            or not set(region) <= set(chain["canonical_positions"])):
        raise HTTPException(409, "CANONICAL_REGION_OR_CHAIN_NOT_QUALIFIED")
    identity, annotation = _uniprot(raw, {"source_url": f"https://rest.uniprot.org/uniprotkb/{target}.json",
                                         "artifact_id": str(entry["id"]), "sha256": entry["sha256"]})
    sequence = identity["sequence"]
    full = [[1, len(sequence)]]
    try:
        protocol = _deployment_protocol()
    except (ValueError, KeyError, OSError):
        raise HTTPException(409,"FROZEN_D2_DEPLOYMENT_COMPONENTS_REQUIRED") from None
    native = {"research_id": str(rid), "accession": target, "isoform": "canonical", "canonical_length": len(sequence),
              "sequence_version": annotation.sequence_version, "canonical_sequence_sha256": annotation.sequence_sha256,
              "formal_construct": {"segments": full, "sequence_sha256": annotation.sequence_sha256},
              "anchor_scope": "SCIENTIST_PROPOSED_BINDING_REGION", "anchors": [{"canonical":i,"aa":sequence[i-1]} for i in region],
              "protocol": protocol, "structure_source": coordinates["structure"], "chain": body.chain}
    why = body.rationale.strip()
    if not why or not body.reference_ligand.strip():
        raise HTTPException(422, "SCIENTIFIC_DECISION_REQUIRED")
    plan = plan_construct(annotation, full, classification="B", purpose="MAIN_COMPARISON", approved=False,
                          rationale=why, evidence=[{"sha256":coordinates["structure"]["sha256"],"justification":why}], policy=native)
    mapping = build_mapping(annotation, plan)
    mapping = replace(mapping, construct_sha256=digest(reviewed_representation(plan.to_dict())))
    source = "Unsigned construct decision " + digest(body.model_dump(mode="json"))
    pins = {"uniprot":{"artifact_id":str(entry["id"]),"sha256":entry["sha256"]},"structure":coordinates["structure"]}
    for role, payload in (("mapping", mapping.to_dict()), ("native_policy",native), ("construct",plan.to_dict())):
        pins[role] = _store(conn,rid,role,canonical_json(payload).encode(),source)
    decision = {"request":body.model_dump(mode="json"),"source_bindings":pins,"scope":"UNSIGNED_SCIENTIFIC_PROPOSAL"}
    content = canonical_json(decision).encode()
    run_id, ex_id, _ = source_run(conn,rid,"structural_decision",hashlib.sha256(content).hexdigest(),body.revision,"UNREVIEWED_INPUT")
    path = guarded(PLATFORM_ROOT/"prospective_inputs"/str(rid)/str(run_id)/"decision.json")
    path.parent.mkdir(exist_ok=True, parents=True)
    store_bytes(path,content)
    register(conn,run_id,ex_id,path,"PREFLIGHT_STRUCTURE_DECISION")
    recheck_materials(conn,rid,body.revision,digest(decision))
    return {"status":"DRAFT_MATERIAL_REGISTERED", "execution_authorized":False}


def structure_router(mutate):
    router = APIRouter(prefix="/api/v1/researches/{research_id}/preflight")
    @router.post("/coordinate-evidence")
    async def capture(research_id:UUID, body:StructureQuery, request:Request):
        return await mutate(request, lambda conn:_capture(conn,research_id,body), offload=True)
    @router.post("/construct-decision")
    async def decide(research_id:UUID, body:Decision, request:Request):
        return await mutate(request, lambda conn:_decide(conn,research_id,body), offload=True)
    return router
