"""Evidence-only projections for independent model seeds, never biological replicates."""
import json
from collections import Counter, defaultdict

from .cpu_references import records
from .cpu_storage import get_blob
from . import m2_prediction_results as predictions
from ..scientific.affinity_outputs import prediction_distribution


def contacts(doc):
    calls = {r["canonical_position"]: r.get("states",{}).get("4.0") for r in doc.get("rows", [])
             if type(r.get("canonical_position")) is int}
    valid = {i for i, x in calls.items() if x in {"OBSERVED_CONTACT", "CONFIRMED_NON_CONTACT"}}
    return {i for i in valid if calls[i] == "OBSERVED_CONTACT"}, valid


def aggregate(runs, distance, references, parents):
    groups = defaultdict(dict)
    for row in runs:
        if row.get("adapter") != "BOLTZ_NATIVE_V1" or row.get("result_binding") not in {
                "VERIFIED_EXECUTION", "M3_CLOUD_TRANSPORT_BOUND_OUTPUT"}:
            continue
        seed = row.get("executed_seed")
        if type(seed) is not int or not row.get("construct_id") or not row.get("molecule_id"):
            continue
        key = (row["molecule_id"], row["construct_id"], row.get("execution_protocol","STANDARD"),
               row.get("frozen_msa_sha256"), row["sequence_sha256"], row.get("construct_role","PRIMARY_TARGET"),
               row.get("accession"), row.get("full_inchikey"))
        if seed in groups[key] and groups[key][seed]["id"] != row["id"]:
            groups[key][seed] = {"id":None, "conflict":True}
        else:
            groups[key][seed] = row
    result = {}
    for key, by_seed in groups.items():
        mid, cid, protocol, msa, seq, role, accession, identity = key
        votes, observed, detail = Counter(), Counter(), []
        label = None
        for seed, row in sorted(by_seed.items()):
            if row.get("conflict"):
                detail.append(dict(seed=seed, conflict=True, hits=None))
                continue
            label = row.get("ligand_name")
            audit = row.get("d2_audit") or {}
            aff = row.get("affinity") or {}
            pose = row.get("pose_id") or next((p["pose_id"] for p in row.get("poses",[]) if p.get("pose_id")),None)
            doc = distance.get(pose) or {}
            hits, valid = contacts(doc) if doc.get("accession") == accession and doc.get("sequence_sha256") == seq else (set(),set())
            votes.update(hits)
            observed.update(valid)
            detail.append(dict(seed=seed, run_id=row["id"], pose_id=pose, nm=aff.get("ic50_like_nm"),
                               binder=(aff.get("raw") or {}).get("affinity_probability_binary"),
                               hits=sorted(hits) if valid else None, stereo=audit.get("stereo"),
                               remap=audit.get("remap_sha256"), qc=audit.get("qc_sha256"),
                               distance_sha256=doc.get("result_sha256")))
        threshold = (len(by_seed)+1)//2
        shared = {i for i,n in votes.items() if n>=threshold}
        known = {i for i,n in observed.items() if votes[i]>=threshold or n-votes[i]>len(by_seed)-threshold}
        refs = []
        if role == "PRIMARY_TARGET":
            for ref in references:
                if ref.get("accession") != accession:
                    continue
                positive, covered = contacts(ref)
                common = known & covered
                union = (shared | positive) & common
                refs.append(dict(name=ref["name"], pose_id=ref["pose_id"], evaluable=len(common),
                                 jaccard=len(shared & positive)/len(union) if union else None))
        result[key] = dict(molecule_id=mid, name=label, construct_id=cid, accession=accession, protocol=protocol,
                           role=role, full_inchikey=identity, sequence_sha256=seq, frozen_msa_sha256=msa,
                           seeds=detail, total=len(detail), threshold=threshold, consensus=sorted(shared),
                           evaluable=sorted(known), contact_n=sum(r["hits"] is not None for r in detail),
                           stereo_pass=sum(r.get("stereo")=="PASS" for r in detail) if protocol=="D2" else None,
                           assets=next(((r.get("d2_audit") or {}).get("assets") for r in by_seed.values()
                                        if r.get("d2_audit")),None),
                           references=refs, retention_pct=None, **prediction_distribution(detail))
    for key, row in result.items():
        if row["role"] != "PRIMARY_TARGET" or not row["frozen_msa_sha256"]:
            continue
        match = next((v for k,v in result.items() if k[0] == parents.get(key[0]) and k[1:-1]==key[1:-1]),None)
        if match:
            anchors = set(match["consensus"]) & set(row["evaluable"])
            if anchors:
                row["retention_pct"] = 100 * len(anchors.intersection(row["consensus"])) / len(anchors)
    return list(result.values())


def load_groups(conn, rid, catalogue=None):
    rows = [predictions.qualified_read(r) for r in records(conn,rid,predictions.RUN)]
    if not rows:
        return []
    if catalogue is None:
        from .cpu_molecule_library import catalog
        catalogue = catalog(conn,rid)
    distance = {}
    for meta in records(conn,rid,"M2_CONTACT_RESULT"):
        if meta.get("method") == "HEAVY_ATOM_DISTANCE" and meta["pose_id"] not in distance:
            doc = json.loads(get_blob(meta["artifact_hash"]))
            if doc.get("pose_id")==meta["pose_id"] and str(doc.get("research_id"))==str(rid):
                distance[meta["pose_id"]] = {**doc, "result_sha256":meta["artifact_hash"]}
    refs = []
    from .m22_native_analysis import experimental_result
    for pose in records(conn,rid,"CPU_POSE_EVIDENCE"):
        if pose.get("source_type") != "EXPERIMENTAL_COMPLEX":
            continue
        try:
            doc = experimental_result(conn,rid,pose["id"],"HEAVY_ATOM_DISTANCE")
        except ValueError:
            continue
        refs.append({**doc, "name":pose.get("label") or pose.get("ligand_name") or "Reference"})
    return aggregate(rows,distance,refs,{k:m.get("parent_id") for k,m in catalogue.items()})
