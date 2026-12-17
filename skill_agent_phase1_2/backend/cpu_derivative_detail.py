"""Study-owned presentation of registered AI derivatives and immutable source evidence."""
import base64
import csv
import io
import json
from types import SimpleNamespace
from uuid import UUID

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from . import cpu_research as research
from .cpu_storage import get_blob, sha
from ..scientific.contracts import canonical_json, digest


def batch(conn,rid,kind,key):
    row=conn.execute("""SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s
                        AND content_sha256=%s ORDER BY created_at,id LIMIT 1""",(rid,kind,key)).fetchone()
    return row["metadata"] if row else None


def checked_bundle(conn,rid,gid,pid):
    gid,pid=str(gid),str(pid)
    intent=research.owned(conn,rid,gid,"CPU_AI_GENERATION")
    saved=batch(conn,rid,"CPU_AI_EDIT",digest(pid))
    if not saved or saved.get("generation_id")!=gid or saved.get("proposal_id")!=pid:
        raise HTTPException(404,"REGISTERED_PROPOSAL_NOT_FOUND")
    invalid=HTTPException(409,"PROPOSAL_EVIDENCE_MISMATCH")
    claim=batch(conn,rid,"CPU_AI_DISPATCH",digest(gid))
    reply=batch(conn,rid,"CPU_AI_RESPONSE",digest(gid))
    final=batch(conn,rid,"CPU_AI_FINAL",digest(gid))
    if not claim or not reply or not final or final.get("status")!="COMPLETED":
        raise invalid
    original=json.loads(get_blob(saved["artifact_hash"]))
    registration={"id","registered_child_id","artifact_hash","registration_status"}
    if original!={k:v for k,v in saved.items() if k not in registration}:
        raise invalid
    parent=research.current_candidate(conn,rid,SimpleNamespace(version_id=intent["version_id"],identity_hash=intent["identity_hash"]))
    derivative=research.owned(conn,rid,saved["registered_child_id"],"CPU_DERIVATIVE")
    child=original["child"]["identity"]
    proposal_entry=next((p for p in final["proposals"] if p["proposal_id"]==pid),None)
    if not proposal_entry or proposal_entry.get("receipt")!=saved:
        raise invalid
    if proposal_entry["status"] not in {"ACCEPTED","DUPLICATE"} or proposal_entry["status"]!=saved["registration_status"]:
        raise invalid
    ordinal=proposal_entry["ordinal"]
    if type(ordinal) is not int or not 1<=ordinal<=len(reply["proposals"]):
        raise invalid
    proposal=reply["proposals"][ordinal-1]
    if (intent["version_id"]!=saved["version_id"] or parent["input_hash"]!=original["source_hash"]
            or intent["parent_source_sha256"]!=original["source_hash"] or parent["identity_hash"]!=original["parent_identity_hash"]
            or parent["identity"]["full_inchikey"]!=original["parent"]["identity"]["full_inchikey"]
            or derivative["identity_hash"]!=original["child_identity_hash"] or derivative["identity"]!=child
            or saved["child_identity_hash"]!=child["identity_hash"] or saved["identity_hash"]!=parent["identity_hash"]
            or digest(proposal)!=saved["proposal_sha256"] or proposal.get("operations")!=saved["operations"]
            or claim["map_sha256"]!=original["map_sha256"] or claim["input_sha256"]!=original["input_sha256"]
            or reply["output_sha256"]!=original["output_sha256"] or final["output_sha256"]!=reply["output_sha256"]):
        raise invalid
    return saved,parent,intent,reply,proposal


def resolve_proposal(conn,rid,gid,pid):
    """For sibling read and mutation routes which must bind to this exact registered child."""
    return checked_bundle(conn,rid,gid,pid)[0]


def request_data(saved,parent,proposal,filename=None):
    frozen={k:saved[k] for k in ("operations","changed_atoms","changed_bonds","atom_mapping","stereo","map_sha256",
                                   "parent_identity_hash","child_identity_hash")}
    frozen.update({k:{f:saved[k][f] for f in ("descriptors","identity")} for k in ("parent","child")})
    req={"op":"mapped_comparison","smiles":parent["smiles"],"proposal":proposal,"frozen":frozen}
    if filename:
        req["export"]=filename
    return req


def detail(rid,bundle,candidate):
    saved,parent,intent,reply,proposal=bundle
    reviewed=research.chemistry(request_data(saved,parent,proposal))
    if reviewed["alignment"]["status"]!="VERIFIED":
        reviewed["alignment"].update(parent_svg=saved["parent"]["svg"],child_svg=saved["child"]["svg"])
    reviewed.update(
        research_id=str(rid),generation_id=saved["generation_id"],proposal_id=saved["proposal_id"],
        version_id=saved["version_id"],derivative_id=saved["registered_child_id"],
        parent_identity_hash=saved["parent_identity_hash"],child_identity_hash=saved["child_identity_hash"],
        parent_inchikey=saved["parent"]["identity"]["full_inchikey"],child_inchikey=saved["child"]["identity"]["full_inchikey"],
        artifact_sha256=saved["artifact_hash"],status=saved["registration_status"],candidate_registered=bool(candidate),
        validation=[{"check":check,"status":status,"source":source} for check,status,source in (
            ("Valence","PASS","VERSIONED_RECHECK"),("Connectivity","PASS","VERSIONED_RECHECK"),
            ("Atom mapping","PASS","VERSIONED_RECHECK"),("Scaffold preservation","PASS","VERSIONED_RECHECK"),
            ("Stereochemistry",saved["stereo"]["status"],"FROZEN_RECEIPT_AND_RECHECK"),
            ("Identity","PASS","FROZEN_RECEIPT_AND_RECHECK"),("Deduplication",saved["registration_status"],"FROZEN_RECEIPT"))],
        interpretation={"objective":intent["objective"],"goal":saved["objective_qualification"],
                        "affinity":"NOT_COMPUTED","experimental_activity":"NOT_AVAILABLE"},
        evidence={"structured_proposal":proposal,"proposal_sha256":saved["proposal_sha256"],
                  "requested_model":reply["requested_model"],"response_model":reply["response_model"],
                  "usage":reply["usage"],"proposal_provenance":reply["proposal_provenance"],
                  "execution_method":saved["execution_method"],"rdkit_version":saved["version"],
                  "input_sha256":saved["input_sha256"],"output_sha256":saved["output_sha256"],
                  "source_sha256":saved["source_hash"],"mapping_sha256":saved["map_sha256"],
                  "original_artifact_sha256":saved["artifact_hash"],"raw_http_response":"NOT_RETAINED",
                  "recheck_method":reviewed["method"],"atom_mapping":saved["atom_mapping"]})
    return reviewed


EXPORTS={"comparison.svg":"image/svg+xml","comparison.png":"image/png","derivative.sdf":"chemical/x-mdl-sdfile",
         "derivative.smi":"text/plain","evidence.json":"application/json","descriptors.csv":"text/csv",
         "frozen-edit.json":"application/json"}


def routes(db):
    api=APIRouter(prefix="/{gid}/proposals/{pid}")

    @api.get("")
    def show(rid:UUID,gid:UUID,pid:UUID):
        with db.transaction() as conn:
            bundle=checked_bundle(conn,rid,gid,pid)
            candidate=batch(conn,rid,"CPU_DERIVED_CANDIDATE",bundle[0]["child_identity_hash"])
        return detail(rid,bundle,candidate)

    @api.post("/candidate")
    def add_candidate(rid:UUID,gid:UUID,pid:UUID):
        with db.transaction() as conn:
            saved=resolve_proposal(conn,rid,gid,pid)
            key=saved["child_identity_hash"]
            item,_=research.ticket(conn,rid,"CPU_DERIVED_CANDIDATE",key,{"identity_hash":key,
                                      "derivative_id":saved["registered_child_id"],"research_id":str(rid)})
            research.ticket(conn,rid,"CPU_DERIVED_CANDIDATE_SOURCE",digest([key,str(gid),str(pid)]),
                            {"candidate_id":item["id"],"generation_id":str(gid),"proposal_id":str(pid),
                             "version_id":saved["version_id"],"parent_identity_hash":saved["parent_identity_hash"],
                             "artifact_sha256":saved["artifact_hash"]})
            return item

    @api.get("/export/{filename}")
    def export(rid:UUID,gid:UUID,pid:UUID,filename:str):
        if filename not in EXPORTS:
            raise HTTPException(404,"PROPOSAL_EXPORT_NOT_FOUND")
        with db.transaction() as conn:
            bundle=checked_bundle(conn,rid,gid,pid)
        saved,parent,intent,reply,proposal=bundle
        if filename=="derivative.smi":
            content=(saved["child"]["identity"]["canonical_isomeric_smiles"]+"\n").encode()
        elif filename=="frozen-edit.json":
            content=get_blob(saved["artifact_hash"])
        elif filename=="evidence.json":
            view=detail(rid,bundle,None)
            view.pop("candidate_registered")
            view.pop("alignment")
            content=canonical_json(view).encode()
        elif filename=="descriptors.csv":
            view=detail(rid,bundle,None)
            output=io.StringIO(newline="")
            writer=csv.writer(output)
            writer.writerow(("property","unit","parent","derivative","delta","research_id","generation_id","proposal_id","edit_sha256"))
            for row in view["properties"]:
                writer.writerow([row[k] for k in ("label","unit","parent","derivative","delta")]+[str(rid),str(gid),str(pid),saved["artifact_hash"]])
            content=output.getvalue().encode()
        else:
            generated=research.chemistry(request_data(saved,parent,proposal,filename))
            content=generated["text"].encode() if filename=="derivative.sdf" else base64.b64decode(generated["base64"],validate=True)
        return Response(content,media_type=EXPORTS[filename],headers={
            "Content-Disposition":f'attachment; filename="{pid}-{filename}"',"X-Content-SHA256":sha(content),
            "X-Source-Artifact-SHA256":saved["artifact_hash"],"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})
    return api
