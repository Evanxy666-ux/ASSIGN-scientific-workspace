"""Read-only projections of research-owned, immutable reference evidence."""
import json
import re

from fastapi import HTTPException

from . import cpu_references, research_management
from .cpu_research import owned
from .cpu_storage import get_blob
from ..scientific.contracts import digest

CONTRACT = "research.reference-library.v1"
FULL_KEY = re.compile(r"[A-Z]{14}-[A-Z]{10}-[A-Z]")
INTENTS = {"ANTAGONIST_INVERSE_AGONIST", "ENZYME_INHIBITION_SELECTIVITY", "ANTAGONIST", "AGONIST", "GENERAL"}


def objective_version(study, intent):
    return digest([study["target_accession"], study.get("species"), study.get("objective"), intent])


def study_intent(study):
    text = (study.get("objective") or "").strip()
    if text.upper() in INTENTS:
        return text.upper()
    terms = set()
    if re.search(r"enzyme.*inhibit|inhibit.*enzyme|酶抑制", text, re.I):
        terms.add("ENZYME_INHIBITION_SELECTIVITY")
    if re.search(r"inverse[ -]agon|反向激动|反激动", text, re.I):
        terms.add("ANTAGONIST_INVERSE_AGONIST")
        text = re.sub(r"inverse[ -]agonis\w*|反向激动|反激动", "", text, flags=re.I)
    if re.search(r"antagon|拮抗", text, re.I) and "ANTAGONIST_INVERSE_AGONIST" not in terms:
        terms.add("ANTAGONIST")
    if re.search(r"\bagonis|(?<!反向)激动", text, re.I):
        terms.add("AGONIST")
    return terms.pop() if len(terms) == 1 else None


def identity_key(ref):
    ident = ref.get("identity") or {}
    smiles = ident.get("canonical_isomeric_smiles")
    key = ident.get("full_inchikey") or ""
    if (not smiles or not FULL_KEY.fullmatch(key) or ident.get("unspecified_stereo")
            or ref.get("identity_grade") in {"B", "D", "E"} or ref.get("computable") is False):
        return None
    # The versioned RDKit canonical SMILES retains charges, salts and isotopes.
    if ident.get("stereo_status") == "UNDEFINED_STEREO" or ident.get("parse_status") not in (None, "VALID"):
        return None
    return digest([key, smiles])


def catalog_id(ref, snapshot_hash):
    if ref.get("historical_molecule_id"):
        return ref["historical_molecule_id"]
    source = ref.get("response_sha256") or snapshot_hash
    return f"ref:{ref['id']}:{digest([source, ref['identity']])[:32]}"


def source_documents(c, rid):
    from .cpu_discoveries import JOB, SNAPSHOT
    docs = []
    for kind in (SNAPSHOT, cpu_references.EVIDENCE):
        for row in cpu_references.records(c, rid, kind):
            sha = row["artifact_hash"]
            doc = json.loads(get_blob(sha))
            legacy = kind == cpu_references.EVIDENCE
            job = owned(c, rid, row["job_id"], cpu_references.SEARCH if legacy else JOB)
            if (doc.get("research_id") != str(rid) or job["id"] != row["job_id"]
                    or doc.get("objective", job.get("objective")) != job.get("objective")
                    or (doc.get("target") or {}).get("accession") not in (None,job.get("target_accession"))):
                raise HTTPException(409, "REFERENCE_SCOPE_MISMATCH")
            if legacy:
                if not job.get("version_id") or doc.get("version_id") != job["version_id"] or row.get("version_id") != job["version_id"]:
                    raise HTTPException(409, "REFERENCE_SCREEN_SCOPE_MISMATCH")
                version = digest(["SCREEN_REFERENCE_V1", job["version_id"], job.get("objective")])
            else:
                if (doc.get("job_id") != job["id"] or doc.get("objective", job.get("objective")) != job.get("objective")
                        or doc.get("objective_version", job.get("objective_version")) != job.get("objective_version")):
                    raise HTTPException(409, "REFERENCE_OBJECTIVE_SCOPE_MISMATCH")
                version = job.get("objective_version")
            docs.append({**doc, "artifact_hash":sha, "job_id":job["id"], "objective":job.get("objective"),
                         "objective_version":version, "legacy":legacy})
    from .m2_historical_assets import reference_documents
    return docs + reference_documents(c, rid)


def distinct_values(items):
    return list({digest(item):item for item in items}.values())


def project(documents, version, scope="current", snapshot_id=None):
    """Documents are newest first within each snapshot contract."""
    if scope not in {"current", "all", "latest", "snapshot"}:
        raise HTTPException(422, "INVALID_REFERENCE_VIEW")
    if scope == "snapshot":
        selected = [d for d in documents if (d.get("registration_id") or d["job_id"]) == str(snapshot_id)]
        if len(selected) != 1:
            raise HTTPException(404, "REFERENCE_SNAPSHOT_NOT_IN_STUDY")
        version = selected[0]["objective_version"]
    elif scope == "all":
        selected = documents
    else:
        selected = [d for d in documents if (version and d["objective_version"] == version)
                    or (scope=="current" and d.get("historical"))]
        if scope == "latest":
            selected = selected[:1]

    grouped = {}
    pending, conflicts, updates = [], [], []
    latest_keys = set()
    latest = next((d for d in selected if d["objective_version"] == version and not d.get("historical")), None)
    for d in selected:
        provenance = {k:d.get(k) for k in ("job_id", "artifact_hash", "objective", "objective_version", "method", "legacy")}
        if d.get("historical"):
            provenance.update(registration_id=d["registration_id"],historical=True)
        for field, bucket in (("pending_references", pending), ("conflicting_evidence", conflicts)):
            for index, record in enumerate(d.get(field, [])):
                bucket.append({**record, "evidence_source":provenance,
                               "evidence_row_id":digest([d["job_id"], d["artifact_hash"], field, index])})
        # An explicit amendment acts only on its cited source occurrence, in the same objective.
        for amendment in d.get("reference_amendments", []):
            if (amendment.get("kind") in {"WITHDRAWN", "CORRECTED", "DISQUALIFIED"}
                    and amendment.get("source_sha256") in {s.get("sha256") for s in d.get("sources", []) if s.get("sha256")}
                    and amendment.get("affected_snapshot") and amendment.get("identity_key")
                    and amendment.get("affected_field") in {"identity","assay","mechanism"}
                    and (amendment["affected_field"]!="assay" or amendment.get("assay_sha256"))):
                updates.append({**amendment, "evidence_source":provenance})
        for index, ref in enumerate(d.get("references", [])):
            key = identity_key(ref)
            qualified = ref.get("identity_status") == "QUALIFIED" or (d["legacy"] and
                        ref.get("identity_status") in (None,"QUALIFIED","PENDING_LOCAL_STEREO_QC")
                        and ref.get("identity",{}).get("identity_hash") and ref.get("properties"))
            if not key or not qualified:
                pending.append({**ref, "evidence_source":provenance,
                                "evidence_row_id":digest([d["job_id"], d["artifact_hash"], "references", index])})
                continue
            if d is latest:
                latest_keys.add(key)
            grouped.setdefault(key, []).append((ref, provenance))
    revoked = {(u["affected_snapshot"],u["identity_key"],u["evidence_source"]["objective_version"],
                u["affected_field"],u.get("assay_sha256") if u["affected_field"]=="assay" else None)
               for u in updates}
    result = []
    for key, occurrences in grouped.items():
        active = []
        for original,s in occurrences:
            anchor=(s["artifact_hash"],key,s["objective_version"])
            if (*anchor,"identity",None) in revoked:
                continue
            assays=[a for a in original.get("assays",[]) if (*anchor,"assay",digest(a)) not in revoked]
            r={**original,"assays":assays,"original_mechanism":original.get("mechanism")}
            if (*anchor,"mechanism",None) in revoked or len(assays)!=len(original.get("assays",[])):
                # Requalification requires an explicit new assertion, independent of the retained identity.
                r.update(target_mechanism_match=False,mechanism_status="MECHANISM_UNRESOLVED",mechanism="MECHANISM_UNRESOLVED")
            active.append((r,s))
        if not active:
            continue
        current = [(r,s) for r,s in active if version and s["objective_version"] == version]
        ref, origin = (current or active)[0]
        assertions = [{**s, "source_id":r["id"], "catalog_id":catalog_id(r,s["artifact_hash"]),
                       "original_mechanism":r.get("original_mechanism"), "identity_status":r.get("identity_status"),
                       "mechanism":r.get("mechanism"), "mechanism_status":r.get("mechanism_status"),
                       "roles":r.get("roles", []), "target_mechanism_match":r.get("target_mechanism_match"),
                       "assays":r.get("assays", []), "source_url":r.get("source_url"),
                       "response_sha256":r.get("response_sha256")} for r,s in active]
        qualified = [r for r,s in current if r.get("mechanism_status") == "MECHANISM_QUALIFIED"
                     and r.get("target_mechanism_match") is True]
        mechanisms = sorted({action.strip() for r in qualified for action in r.get("mechanism","").split("/") if action.strip()})
        conflict = (any(r.get("mechanism_status") == "CONFLICTING_EVIDENCE" for r,s in current)
                    or bool({"ANTAGONIST","INVERSE_AGONIST"} & set(mechanisms) and {"AGONIST","PARTIAL_AGONIST"} & set(mechanisms)))
        status = "CONFLICTING_EVIDENCE" if conflict else "MECHANISM_QUALIFIED" if mechanisms else "MECHANISM_UNRESOLVED"
        result.append({**ref, "identity_key":key, "catalog_id":catalog_id(ref,origin["artifact_hash"]),
                       "source_job_id":origin["job_id"], "source_snapshot":origin["artifact_hash"],
                       "roles":sorted({role for r,s in active if (r,s) in current or s.get("historical") for role in r.get("roles",[])
                                     if role != "MECHANISM_QUALIFIED_REFERENCE" or status == "MECHANISM_QUALIFIED"}),
                       "mechanism_status":status, "target_mechanism_match":status=="MECHANISM_QUALIFIED",
                       "mechanism":" / ".join(mechanisms) if status=="MECHANISM_QUALIFIED" else status,
                       "assays":distinct_values(a for r,s in active for a in r.get("assays",[])),
                       "coverage_status":"IN_LATEST_SNAPSHOT" if key in latest_keys else "OUTSIDE_LATEST_COVERAGE",
                       "objective_relevance":"CURRENT_OBJECTIVE" if current else "HISTORICAL_SOURCE" if origin.get("historical") else "OTHER_OBJECTIVE",
                       **({"source_registration_id":origin["registration_id"]} if origin.get("historical") else {}),
                       "assertions":assertions})
    inputs = [digest([d["registration_id"],d["artifact_hash"]]) if d.get("historical") else d["artifact_hash"] for d in selected]
    return {"scope":scope, "objective_version":version, "contract":CONTRACT,
            "view_hash":digest([CONTRACT,scope,version,inputs]), "source_hashes":[d["artifact_hash"] for d in selected],
            "references":result, "pending_references":pending, "conflicting_evidence":conflicts,
            "amendments":updates, "latest_job":latest["job_id"] if latest else None}


def library_view(c, rid, *, scope="current", objective=None, intent=None, snapshot_id=None):
    study = research_management.lookup(c, rid)
    docs = source_documents(c, rid)
    if intent and intent not in INTENTS:
        raise HTTPException(422, "UNKNOWN_DISCOVERY_OBJECTIVE")
    versions = {d["objective_version"]:d["objective"] for d in docs if d.get("objective_version")}
    current_intent = intent or study_intent(study)
    default = objective_version(study, current_intent) if current_intent else None
    if objective and objective not in versions and objective != default:
        raise HTTPException(404, "REFERENCE_OBJECTIVE_NOT_IN_STUDY")
    view = project(docs, objective or default, scope, snapshot_id)
    # An explicitly browsed past objective retains its original assertions.
    # Its labels may not be used as qualifications under today's selected objective.
    if view["objective_version"] != default:
        current_view = project(docs, default)
        view["context_view_hash"] = current_view["view_hash"]
        context = {r["identity_key"]:r for r in current_view["references"]}
        for r in view["references"]:
            active = context.get(r["identity_key"], {})
            r["context_relevance"] = "CURRENT_OBJECTIVE" if active else "OTHER_OBJECTIVE"
            r["context_mechanism_status"] = active.get("mechanism_status", "MECHANISM_UNRESOLVED")
            r["context_mechanism"] = active.get("mechanism", "MECHANISM_UNRESOLVED")
    return {**view,"research_id":str(rid),"default_intent":current_intent,"default_objective_version":default,
            "objectives":[{"version":v,"intent":i} for v,i in versions.items()],
            "snapshots":[{k:d[k] for k in ("job_id","objective_version","objective","artifact_hash","legacy")} for d in docs if not d.get("historical")]}
