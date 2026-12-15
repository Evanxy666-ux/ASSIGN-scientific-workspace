"""Versioned, deterministic assistant actions. No action approves or submits a cloud run."""
from functools import lru_cache
import json
import re
from urllib.request import Request, urlopen
from uuid import UUID
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, StrictBool

from ..scientific.contracts import digest
from . import cpu_research, m2_packages
from .cpu_references import records
from .models import StrictModel

PLAYBOOK = ("Use an intact short 7TM receptor or one contiguous annotated domain with terminal context. "
            "Separate off-target hypotheses. Compare only matched constructs, protocol and frozen MSA. "
            "Never approve GPU tasks. Model seeds are not biological replicates. A prediction is not a measurement.")
TOOLS = {
    "advise_construct_window":"Check an annotated canonical domain or full length for the specified accession.",
    "preflight_and_draft_d2_cloud_plan":"Check registered inputs for a Full D2 proposal. Use the explicit UI to save.",
    "recommend_syncraft_cloud_shortlist":"Read the qualified local screening shortlist and matched second round.",
}


class Action(StrictModel):
    allow_local_action: StrictBool = False
    target_accession: str | None = Field(default=None,pattern=r"^[A-Z0-9]{6,10}$")
    profile_id: UUID | None = None
    construct_id: UUID | None = None
    molecule_ids: list[str] = Field(default_factory=list,max_length=64)


def feature_summary(doc):
    length = len(doc["sequence"]["value"])
    features = []
    for f in doc.get("features",[]):
        if f["type"] not in ("Domain","Transmembrane","Active site","Binding site","Region"):
            continue
        loc = f["location"]
        start,end = (loc[k].get("value") for k in ("start","end"))
        if start and end and 1 <= start <= end <= length:
            features.append(dict(type=f["type"],description=f.get("description",""),start=start,end=end))
    spans = []
    for r in doc.get("uniProtKBCrossReferences",[]):
        if r.get("database") != "PDB":
            continue
        for prop in r.get("properties",[]):
            if prop["key"] == "Chains":
                spans.extend([int(a),int(z)] for a,z in re.findall(r"=(\d+)-(\d+)",prop["value"]) if 1<=int(a)<=int(z)<=length)
    return dict(accession=doc["primaryAccession"],length=length,features=features,spans=spans,
                gene_symbol=next((g["geneName"]["value"] for g in doc.get("genes",[]) if g.get("geneName")),None))


@lru_cache(maxsize=256)
def protein(accession):
    if not re.fullmatch("[A-Z0-9]{6,10}",accession):
        raise HTTPException(422,"UNIPROT_ACCESSION_INVALID")
    req = Request("https://rest.uniprot.org/uniprotkb/"+accession+".json",
                  headers={"Accept":"application/json","User-Agent":"ASSIGN/0.8"})
    try:
        with urlopen(req,timeout=18) as resp:
            doc = json.loads(resp.read(8*1024**2))
    except (OSError,ValueError):
        raise HTTPException(503,"UNIPROT_LOOKUP_UNAVAILABLE") from None
    if doc.get("primaryAccession") != accession or doc.get("organism",{}).get("taxonId") != 9606:
        raise HTTPException(409,"HUMAN_CANONICAL_ACCESSION_REQUIRED")
    return doc


def advise_construct_window(info):
    n = info["length"]
    if 120 <= n <= 450:
        return dict(start=1,end=n,reason="FULL_LENGTH_JUSTIFIED",basis="Intact canonical chain")
    regions = info["features"]
    sites = [f["start"] for f in regions if f["type"] in ("Active site","Binding site")]
    candidates = []
    for f in regions:
        if f["type"]!="Domain":
            continue
        a,z = f["start"],f["end"]
        if not 120 <= z-a+1 <= 750:
            continue
        spans = [(x,y) for x,y in info["spans"] if x<=z and y>=a and max(z,y)-min(x,a)+1<=710]
        priority = (bool(re.search("kinase|catalytic|ligand.binding", f["description"], re.I)),
                    any(a<=s<=z for s in sites), bool(spans),z-a)
        if spans:
            x,y = max(spans,key=lambda p:min(z,p[1])-max(a,p[0]))
            a,z = min(a,x),max(z,y)
        candidates.append((priority,a,z,f["description"]))
    if not candidates:
        # A continuous PDB span is independent structural evidence; never guess a fragment.
        candidates = [((False,False,True,z-a),a,z,"PDB chain span") for a,z in info["spans"] if 160<=z-a+1<=710]
    if not candidates:
        raise HTTPException(409,"ANNOTATED_DOMAIN_OR_STRUCTURE_REQUIRED")
    _,a,z,label = max(candidates)
    length = min(750,max(200,z-a+41))
    start = max(1,min(n-length+1,(a+z-length+1)//2))
    end = start + length - 1
    if not 1 <= start <= a <= z <= end <= n:
        raise HTTPException(409,"INVALID_DOMAIN_WINDOW")
    return dict(start=start,end=end,reason="CONTIGUOUS_FUNCTIONAL_DOMAIN",basis=f"{label} · {a}–{z}")


def register_source(conn,study,doc,role):
    from .m3_cloud_jobs import full_length_record
    info = feature_summary(doc)
    if study["species"].casefold()!=doc["organism"]["scientificName"].casefold():
        raise HTTPException(409,"UNIPROT_SEQUENCE_OR_SPECIES_MISMATCH")
    accession = info["accession"]
    seq = doc["sequence"]["value"]
    row = full_length_record({**study,"target_accession":accession},f">{accession}\n{seq}\n")
    row.update(construct_role=role,gene_symbol=info["gene_symbol"],uniprot_evidence=info)
    return m2_packages.ticket(conn,study["id"],m2_packages.history.CONSTRUCT,digest(row),row)[0]


def recommendation(conn,rid):
    from .syncraft_campaign import latest
    from .seed_consensus import load_groups
    campaign = latest(conn,rid)
    if not campaign:
        raise HTTPException(409,"CAMPAIGN_REQUIRED")
    rows = [r for r in campaign["items"] if r["id"] in campaign["top8"]]
    groups = [g for g in load_groups(conn,rid) if g["molecule_id"] in campaign["top8"]
              and g["construct_id"]==campaign["construct_id"] and g["frozen_msa_sha256"]==campaign["frozen_msa_sha256"]
              and g["role"]=="PRIMARY_TARGET" and g["protocol"]=="D2" and g["n"]==g["total"]==g["stereo_pass"]==5
              and g["contact_n"]==5 and g["retention_pct"] is not None]
    groups.sort(key=lambda r:(-r["retention_pct"],r["median_nm"]))
    return {"construct_id":campaign["construct_id"],"top8":campaign["top8"],"recommendations":sorted(rows,key=lambda v:-v["score"]),
            "probes":[r["name"] for r in groups[:2]] if len(groups)==8 else [],
            "status":"HEURISTIC_ONLY_PENDING_EXPERIMENTAL_VALIDATION"}


def dispatch(conn,rid,tool,body):
    from .m3_cloud_jobs import PlanInput, create_plan, profile_by_id, ready_overlay
    from .m3_construct_window import register_window
    study, options, constructs = m2_packages.available(conn,rid)
    if tool=="advise_construct_window":
        acc = body.target_accession or study["target_accession"]
        role = "PRIMARY_TARGET" if acc==study["target_accession"] else "OFF_TARGET"
        doc = protein(acc)
        info = feature_summary(doc)
        advice = advise_construct_window(info)
        result = dict(**info, **advice, construct_role=role)
        if body.allow_local_action:
            source = register_source(conn,study,doc,role)
            if advice["reason"]!="FULL_LENGTH_JUSTIFIED":
                source = register_window(conn,study,source,advice["start"],advice["end"])[1]
            result["construct_id"] = source["id"]
        return result
    if tool=="recommend_syncraft_cloud_shortlist":
        return recommendation(conn,rid)
    if tool!="preflight_and_draft_d2_cloud_plan":
        raise HTTPException(404,"ASSISTANT_TOOL_NOT_FOUND")
    chosen = next((r for r in constructs if str(r["id"])==str(body.construct_id)),None)
    if (not body.profile_id or not chosen or not body.molecule_ids
            or any(m not in options for m in body.molecule_ids)):
        raise HTTPException(422,"EXPLICIT_D2_PLAN_INPUTS_REQUIRED")
    ready_overlay(profile_by_id(conn,body.profile_id))
    pairs = {options[m]["full_inchikey"]:options[m]["smiles"] for m in body.molecule_ids}
    if len(pairs)!=len(body.molecule_ids):
        raise HTTPException(409,"DUPLICATE_D2_LIGAND")
    if not body.allow_local_action:
        cpu_research.chemistry({"op":"preflight_d2","items":pairs})
    seeds = [17,29,43] if chosen.get("construct_role")=="OFF_TARGET" else [17,29,43,53,71]
    if not body.allow_local_action:
        return dict(status="PREFLIGHT_ONLY",seeds=seeds,ready=True)
    return create_plan(conn,rid,PlanInput(profile_id=body.profile_id,construct_id=body.construct_id,
                       molecule_ids=body.molecule_ids,seeds=seeds,protocol="D2",max_plan_runtime_sec=86400,
                       msa_mode="STAGE0_FREEZE_EXTERNAL"))
