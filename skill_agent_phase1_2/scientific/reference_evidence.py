"""Public research evidence discovery with bounded, auditable sampling."""
import hashlib
import json
import re
from pathlib import Path

from .discovery_literature import names_of, objectives, retrieve
from . import discovery_enzyme_literature
from .discovery_pharmacology import discover_references
from .public_evidence_transport import PublicFetchError, Transport

DISCOVERY_VERSION = "PUBLIC_EVIDENCE_DISCOVERY_V5"
UNIPROT = re.compile(r"(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})")


def strategy_pin(objective=None, stages=None):
    # Include normalized source bytes so deployments using different native line endings agree.
    def module_digest(filename):
        source = Path(__file__).with_name(filename).read_text(encoding="utf8")
        return hashlib.sha256(source.encode()).hexdigest()
    pinned = {"strategy":DISCOVERY_VERSION, "ranking":"PUBLICATIONS_OBJECTIVE_EXPERIMENT_V5",
            "literature_source_sha256":module_digest("discovery_literature.py"),
            "pharmacology":"OBJECTIVE_STRATIFIED_EXPERIMENT_SERIES_V2",
            "pharmacology_source_sha256":module_digest("discovery_pharmacology.py")}
    if (objective and "ENZYME_INHIBITION" in objectives(objective) and
            (stages is None or "literature" in stages)):
        pinned.update(strategy="PUBLIC_EVIDENCE_DISCOVERY_V6_ENZYME", retrieval=discovery_enzyme_literature.METHOD,
                      retrieval_source_sha256=module_digest("discovery_enzyme_literature.py"))
    return pinned


def evidence_changes(before, after):
    """Compare only stable research content; retrieval metadata changes on every refresh."""
    collections = {"papers":("paper_inventory",lambda p:p.get("pmid") or p.get("doi")),
                   "references":("references",lambda r:r["identity"]["full_inchikey"]),
                   "activities":("references",lambda r:r.get("source_id"))}
    result={}
    transient={"response_sha256","source_sha256","assay_sha256","retrieved_at","received_at","source_version",
               "svg","admet","properties","identity_hash"}
    def stable(obj):
        if isinstance(obj,dict):
            return {k:stable(v) for k,v in obj.items() if k not in transient}
        return [stable(v) for v in obj] if isinstance(obj,list) else obj
    for group,(field,identity) in collections.items():
        def index(doc):
            records=doc.get(field,doc.get("papers",[]) if field=="paper_inventory" else [])
            if group=="activities":
                records=[a for r in records for a in r.get("assays",[])]
            return {str(identity(r)):hashlib.sha256(json.dumps(stable(r),sort_keys=True).encode()).hexdigest()
                    for r in records if identity(r) is not None}
        old,new=index(before),index(after)
        result[group]={"added":sorted(new.keys()-old.keys()),"changed":sorted(k for k in new.keys()&old.keys() if new[k]!=old[k]),
                       "unchanged":sorted(k for k in new.keys()&old.keys() if new[k]==old[k]),
                       "outside_current_coverage":sorted(old.keys()-new.keys())}
    return result


def discover(accession, objective, transport, *, species=None, stages=("literature","references"), progress=None):
    accession = accession.strip().upper()
    if not UNIPROT.fullmatch(accession):
        raise ValueError("PUBLIC_ACCESSION_REQUIRED")
    wanted = objectives(objective)
    if not stages or set(stages)-{"literature","references"}:
        raise ValueError("UNKNOWN_DISCOVERY_STAGE")
    progress = progress or (lambda stage, info: None)
    pinned = strategy_pin(objective, stages)
    out = {"method":pinned["strategy"],"papers":[],"references":[],"queries":[],"sources":[],
           "sentinels":[],"provisional_evidence":[],"target":{},"limitations":[],"coverage":{},"funnel":{},
           "paper_inventory":[],"outcomes":{},"source_errors":[], "phase_receipts":[], "strategy_pin":pinned}
    def fetch(source, url, raw):
        try:
            # Archived endpoints retain their research-local transport protocol.
            bucket="literature" if isinstance(transport,Transport) and source in {"pubmed","europepmc"} else source
            data,receipt=(transport.read if raw else transport.json)(bucket,url)
            out["sources"].append(receipt)
            return data,receipt
        except (OSError,PublicFetchError,ValueError) as exc:
            code=str(exc)
            if code in {"CANCELLED","DISCOVERY_TIMEOUT","DESTINATION_DENIED","CACHE_HASH_MISMATCH"}:
                raise
            if not re.fullmatch(r"[A-Z_]+(?::[0-9A-Z_]+)?",code):
                code="PUBLIC_RESPONSE_INVALID"
            out["source_errors"].append({"source":source,"code":code})
            message=source+": "+code
            if message not in out["limitations"]:
                out["limitations"].append(message)
            return (b"" if raw else {}),{}
    def read(source,url):
        return fetch(source,url,False)
    def stage(name):
        if hasattr(transport, "work_stage"):
            transport.work_stage = name
    stage("target")
    progress("TARGET_IDENTIFICATION",{})
    protein,receipt=read("uniprot",f"https://rest.uniprot.org/uniprotkb/{accession}.json")
    organism=protein.get("organism") or {}
    if protein.get("primaryAccession")!=accession or not organism.get("scientificName"):
        out["limitations"].append("Public target accession not verified")
        out["outcomes"]["target"]="TARGET_NOT_VERIFIED"
        return out
    if species and species.strip().casefold()!=organism["scientificName"].casefold():
        out["limitations"].append("STUDY_SPECIES_MISMATCH")
        out["outcomes"]["target"]="SPECIES_MISMATCH"
        return out
    names=names_of(protein)
    out["target"]={"accession":accession,"species":organism["scientificName"],"taxonomy_id":organism.get("taxonId"),
                   "gene":next((g["geneName"]["value"] for g in protein.get("genes",[]) if g.get("geneName")),None),
                   "name":protein.get("proteinDescription",{}).get("recommendedName",{}).get("fullName",{}).get("value"),
                   "aliases":names,"source_sha256":receipt["sha256"],
                   "chembl_cross_references":sorted({record["id"] for record in protein.get("uniProtKBCrossReferences",[])
                       if record.get("database")=="ChEMBL" and re.fullmatch(r"CHEMBL[0-9]+", record.get("id",""))})}
    out["outcomes"]["target"]="VERIFIED"
    if "literature" in stages:
        stage("literature")
        progress("LITERATURE_RETRIEVAL",{"target":accession})
        retrieve_publications = discovery_enzyme_literature.retrieve if "retrieval" in pinned else retrieve
        retrieve_publications(out,names,wanted,read,lambda s,u:fetch(s,u,True))
        out["outcomes"]["literature"]=("LITERATURE_AVAILABLE" if out["papers"] else
                                      "SOURCE_UNAVAILABLE" if out["source_errors"] else "ZERO_ELIGIBLE_PUBLICATIONS")
    if "references" in stages:
        stage("references")
        progress("ACTIVITY_RETRIEVAL",{"target":accession})
        available = getattr(transport, "remaining", None)
        cache = transport.chembl_cache() if hasattr(transport, "chembl_cache") else (set(), None)
        discover_references(out,wanted,read,progress, cache=cache,
                            remaining=(lambda: available("chembl")) if available else (lambda: 42),
                            update=getattr(transport, "phase", None)=="update")
        out["phase_receipts"].append({"stage":"reference_discovery","target_mapping":out["coverage"].get("target_resolution",[]),
                                      "activity_pages":out["coverage"].get("activity_pages",[]),
                                      "stop_reason":out["coverage"].get("reference_stop","AVAILABLE_EVIDENCE_REVIEWED")})
        out["outcomes"]["references"]=("PENDING_LOCAL_CHEMISTRY" if out["references"] else
            "BUDGET_EXHAUSTED" if out["coverage"].get("reference_stop")=="REQUEST_BUDGET_EXHAUSTED"
            or any(e["source"]=="chembl" and e["code"]=="REQUEST_BUDGET_EXHAUSTED" for e in out["source_errors"])
            else "SOURCE_UNAVAILABLE" if any(e["source"]=="chembl" for e in out["source_errors"]) else "NO_ELIGIBLE_REFERENCES")
    return out
