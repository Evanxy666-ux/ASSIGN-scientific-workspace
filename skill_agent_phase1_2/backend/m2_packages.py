"""Research-authorized offline prediction package preparation."""
import base64
import binascii
from datetime import datetime, timezone
import csv
import gzip
import json
import os
from io import BytesIO
from zipfile import ZipFile
from ..scientific.m2_external_handoff import pending, validate_standard_contract
import re
import subprocess
import json
from .config import PROJECT,rdkit_command
from ..scientific.m2_d2_package import input_provider
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field
from . import cpu_molecule_library as library, m2_historical_assets as history
from . import m22_fresh_grant as fresh
from .cpu_research import owned,ticket
from .cpu_storage import get_blob,put_blob
from .models import StrictModel
from .research_management import lookup
from ..scientific import m2_prediction_package as builder
from ..scientific.contracts import digest

PACKAGE = "M2_PREDICTION_PACKAGE"
class CustomConstruct(StrictModel):
    fasta: str = Field(min_length=4,max_length=45000)
    type: Literal["full length","functional domain","experimental construct","custom sequence","continuous region"]
    canonical_positions: list[int|None] = Field(min_length=1,max_length=20000)

class Package(StrictModel):
    molecule_id: str = Field(min_length=1,max_length=350)
    construct_id: UUID|None = None
    custom_construct: CustomConstruct|None = None
    protocol: Literal["STANDARD","D2","RECONSTRUCTED"]="STANDARD"
    guidance: Literal["UNCONSTRAINED","POCKET","TEMPLATE"]="UNCONSTRAINED"
    seed: int=Field(default=17,ge=0,lt=2**31,strict=True)
    recycling: int=Field(default=3,ge=1,le=32,strict=True)
    sampling: int=Field(default=200,ge=1,le=1000,strict=True)
    samples: int=Field(default=1,ge=1,le=16,strict=True)
    affinity_sampling: int=Field(default=200,ge=1,le=1000,strict=True)
    affinity_samples: int=Field(default=3,ge=1,le=16,strict=True)
    potentials: bool=False
    mw_correction: bool=False
    force: bool=False
    canonical_contacts: list[int]=Field(default_factory=list,max_length=500)
    pocket_distance: float=Field(default=6,ge=1,le=20,allow_inf_nan=False)
    template_threshold: float=Field(default=2,gt=0,le=20,allow_inf_nan=False)
    template_chain: str=Field(default="",max_length=8,pattern=r"^[A-Za-z0-9]*$")
    msa_data: str|None=Field(default=None,max_length=24_000_000)
    processed_msa_data: str|None=Field(default=None,max_length=24_000_000)
    template_data: str|None=Field(default=None,max_length=3200000)

def decode_file(s):
    if s is None:
        return None
    try:
        return builder.unzip_text(base64.b64decode(s,validate=True))
    except (ValueError,OSError,EOFError,binascii.Error):
        raise HTTPException(422,"PREDICTION_ATTACHMENT_INVALID") from None

def available(c,rid):
    s=lookup(c,rid)
    data=history.project(c,rid)
    catalog=library.catalog(c,rid)
    options={str(m["id"]):dict(m) for m in catalog.values() if m.get("grade") in ("A","C") and m.get("full_inchikey")}
    for role in data["molecules"]:
        m=options.get(str(role["id"]))
        if m is not None:
            m.update(name=role["label"],role=role["role"],historical_source={"registry_sha256":role["registry_sha256"],
                     "sdf_sha256":role["sdf_sha256"],"role_registration_id":role["role_registration_id"]})
    return s,options,data["constructs"]

def registered_standard_input(conn, rid, input_sha256, *, package_sha256=None, manifest_sha256=None):
    """Resolve the original study-owned specification. A YAML alone may fit several requests."""
    if not input_sha256:
        return None
    matches = []
    for record in history.cpu_references.records(conn, rid, PACKAGE):
        if record.get("protocol") != "STANDARD":
            continue
        archive_hash = record["package_sha256"]
        if package_sha256 and archive_hash != package_sha256:
            continue
        if record.get("input_yaml_sha256", input_sha256) != input_sha256:
            continue
        # Legacy tickets keep their exact manifest and config in their immutable server-made ZIP.
        with ZipFile(BytesIO(get_blob(archive_hash))) as archive:
            raw_manifest = archive.read("manifest.json")
            manifest = json.loads(raw_manifest)
            hashes = manifest["member_hashes"]
            if hashes.get("input.yaml") != input_sha256:
                continue
            if manifest_sha256 and builder.fingerprint(raw_manifest) != manifest_sha256:
                continue
            config_raw = archive.read("prediction_config.json")
            run_raw = archive.read("run_manifest.json")
            if (hashes["prediction_config.json"] != builder.fingerprint(config_raw)
                    or hashes["run_manifest.json"] != builder.fingerprint(run_raw)
                    or builder.fingerprint(archive.read("input.yaml")) != input_sha256):
                raise ValueError("REGISTERED_PACKAGE_CONTENT_CONFLICT")
        config,run = json.loads(config_raw),json.loads(run_raw)
        if manifest.get("specification_version") == 2:
            validate_standard_contract(manifest, config, run)
        origin = record.get("external_origin")
        if origin:
            handoff = json.loads(get_blob(origin["handoff_sha256"]))
            if (handoff != pending(origin["research_id"], origin["package_id"], archive_hash, manifest,
                                   registered_construct_id=origin["construct_id"])
                    or origin["operator_source"]["specification_sha256"] != handoff["specification_sha256"]):
                raise ValueError("REGISTERED_EXTERNAL_SOURCE_CONFLICT")
        else:
            handoff = pending(rid, record["id"], archive_hash, manifest, registered_construct_id=record["construct_id"])
        molecule = manifest["molecule"]
        construct = manifest["construct"]
        if (manifest["protocol"] != "STANDARD" or molecule["id"] != (origin["molecule_id"] if origin else record["molecule_id"])
                or manifest["seed"] != record["seed"]):
            raise ValueError("REGISTERED_PACKAGE_IDENTITY_CONFLICT")
        matches.append({
            "package_id": record["id"], "package_sha256": archive_hash,
            "manifest_sha256": builder.fingerprint(raw_manifest), "member_hashes": hashes,
            "specification_sha256": handoff["specification_sha256"],
            "config_sha256": hashes["prediction_config.json"], "native_cli": run["native_cli"],
            "specification_version": manifest.get("specification_version", 1), "potentials": config.get("potentials"),
            "expected_model_version": json.loads(run_raw).get("expected_boltz_version"),
            "molecule_id": record["molecule_id"], "role": molecule["role"], "full_inchikey": molecule["full_inchikey"],
            "identity_hash": molecule["identity_hash"], "smiles": molecule["smiles"],
            "construct_id": record["construct_id"], "sequence_sha256": construct["sequence_sha256"],
            "accession": construct["accession"], "species": construct["species"], "requested_seed": record["seed"],
        })
    if len(matches) > 1:
        raise ValueError("AMBIGUOUS_REGISTERED_SPECIFICATION_SUPPLY_ORIGINAL_PACKAGE")
    if (package_sha256 or manifest_sha256) and not matches:
        raise ValueError("REGISTERED_PACKAGE_SCOPE_OR_INPUT_MISMATCH")
    return matches[0] if matches else None


def compile_registered(c,rid,body,*,msa_bytes: bytes | None = None):
    s,options,constructs=available(c,rid)
    m=options.get(body.molecule_id)
    if m is None:
        raise HTTPException(422,"REGISTERED_COMPLETE_LIGAND_REQUIRED")
    if bool(body.construct_id)==bool(body.custom_construct):
        raise HTTPException(422,"SELECT_ONE_CONSTRUCT")
    if body.custom_construct is not None:
        custom=body.custom_construct
        lines=custom.fasta.strip().splitlines()
        if not lines or not lines[0].startswith(">") or s["target_accession"] not in re.findall("[A-Za-z0-9-]+",lines[0][1:]):
            raise HTTPException(422,"FASTA_ACCESSION_MISMATCH")
        sequence="".join(x.strip().upper() for x in lines[1:])
        try:
            raw=custom.fasta.encode("ascii")
        except UnicodeError:
            raise HTTPException(422,"ASCII_FASTA_REQUIRED") from None
        construct={"accession":s["target_accession"],"species":s.get("species"),"sequence":sequence,"type":custom.type,
                   "sequence_sha256":builder.fingerprint(sequence.encode()),"canonical_positions":custom.canonical_positions,"fasta_sha256":builder.fingerprint(raw)}
    else:
        construct=next((x for x in constructs if x["id"]==str(body.construct_id)),None)
        if construct is None:
            raise HTTPException(404,"CONSTRUCT_NOT_IN_STUDY")
    if construct.get("construct_role") == "OFF_TARGET":
        s = {**s, "target_accession":construct["accession"]}
    msa = builder.unzip_text(msa_bytes) if msa_bytes is not None else decode_file(body.msa_data)
    grant = fresh.input_package(c, rid, m, construct, body, msa)
    if not s.get("species"):
        raise HTTPException(422,"RESEARCH_SPECIES_REQUIRED")
    profile=library.worker({"op":"inspect","smiles":[m["smiles"]]},30)["profiles"][m["smiles"]]
    if profile.get("grade")!="A" or profile["identity"]["full_inchikey"]!=m["full_inchikey"] or profile["identity"]["fragment_count"]!=1:
        raise HTTPException(422,"REGISTERED_LIGAND_IDENTITY_CONFLICT")
    m["heavy_atoms"]=profile["descriptors"]["HeavyAtomCount"]
    config=body.model_dump(exclude={"custom_construct","molecule_id","construct_id","msa_data","template_data","processed_msa_data"})
    d2_inputs=None
    if body.processed_msa_data is not None:
        if body.protocol!="D2" or msa is None:
            raise HTTPException(422,"D2_RAW_AND_PROCESSED_MSA_REQUIRED")
        provider=input_provider()
        if provider is None:
            raise HTTPException(422,"D2_TRUSTED_RUNNER_PROFILE_REQUIRED")
        registered=m.get("historical_source") or {}
        if not registered.get("sdf_sha256"):
            raise HTTPException(422,"D2_AUTHORITY_SDF_SOURCE_REQUIRED")
        sdf=get_blob(registered["sdf_sha256"])
        probe={"sdf":base64.b64encode(sdf).decode("ascii"),"smiles":m["smiles"],"full_inchikey":m["full_inchikey"]}
        if not library._CPU_SLOT.acquire(timeout=5):
            raise HTTPException(409,"LOCAL_CPU_WORKER_BUSY")
        try:
            done=subprocess.run(rdkit_command("skill_agent_phase1_2.scientific.m2_d2_sdf"),cwd=PROJECT,
                                input=json.dumps(probe).encode(),capture_output=True,timeout=30,check=False,
                                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except (OSError,subprocess.TimeoutExpired):
            raise HTTPException(422,"D2_CHEMISTRY_WORKER_UNAVAILABLE") from None
        finally:
            library._CPU_SLOT.release()
        if done.returncode or len(done.stdout)>64000:
            raise HTTPException(422,"D2_AUTHORITY_SDF_IDENTITY_CONFLICT")
        d2_inputs={"processed":decode_file(body.processed_msa_data),"sdf":sdf,"stereo":json.loads(done.stdout),"provider":provider}
    try:
        raw_pkg,manifest=builder.compile_input(s,m,construct,config,msa=msa,template=decode_file(body.template_data),d2_inputs=d2_inputs,
              standard_version=1 if grant and not grant.get("input_revision") else 2)
    except (ValueError,TypeError,KeyError,UnicodeError,csv.Error) as exc:
        message=str(exc)
        raise HTTPException(422,message if re.fullmatch("[A-Z0-9_]{3,90}",message) else "PREDICTION_INPUT_INVALID") from None
    fresh.record_package(c, rid, builder.fingerprint(raw_pkg), manifest=manifest, config=config,
                         registered_construct_id=construct.get("id"))
    if body.custom_construct:
        put_blob(raw)
        construct_key=digest(construct)
        construct,created=ticket(c,rid,history.CONSTRUCT,construct_key,construct)
        if created:
            from .m22_validation import reserve
            reserve(c,rid,"prediction_input_construct",construct_key,{"construct":1}, context={"sequence_sha256":construct["sequence_sha256"]})
    sha=put_blob(raw_pkg)
    return ticket(c,rid,PACKAGE,sha,{"package_sha256":sha,"contract":builder.VERSION,"construct_id":construct["id"],
             "molecule_id":m["id"],"input_yaml_sha256":manifest["member_hashes"]["input.yaml"],"protocol":body.protocol,"seed":body.seed,"guidance":body.guidance,
             "qualification":manifest["qualification"],"limits":manifest["limits"],"warnings":manifest["scientific_warnings"],
             "potentials":body.potentials, "specification_version":manifest.get("specification_version",1),
             "gpu_execution":manifest["gpu_execution"]})[0]

def package_summaries(c, rid):
    rows = history.cpu_references.records(c, rid, PACKAGE)
    for row in rows:
        if row["protocol"] == "STANDARD" and "potentials" not in row:
            # Legacy records predate the list-field. Read their immutable configuration.
            with ZipFile(BytesIO(get_blob(row["package_sha256"]))) as archive:
                raw = archive.read("prediction_config.json")
                manifest = json.loads(archive.read("manifest.json"))
                if manifest["member_hashes"].get("prediction_config.json") != builder.fingerprint(raw):
                    raise ValueError("REGISTERED_PACKAGE_CONTENT_CONFLICT")
                row["potentials"] = json.loads(raw).get("potentials")
    return rows


def router(db,mutate):
    api=APIRouter(prefix="/api/v1/researches/{rid}/cpu/binding-predictions")
    @api.get("/package-inputs")
    def inputs(rid:UUID):
        with db.transaction() as c:
            _,molecules,constructs=available(c,rid)
            packages = package_summaries(c, rid)
            source_mode = None
            if os.environ.get("ASSIGN_M22_ACCEPTANCE") in {"formal", "formal-rehearsal"}:
                deployed = fresh.active(check_time=False)
                if deployed and deployed.get("external_source") and deployed["research_id"] == str(rid):
                    expires = datetime.fromisoformat(deployed["expires_at"])
                    source_mode = deployed["phase"] if datetime.now(timezone.utc) < expires else "EXPIRED"
                    if source_mode == "INPUT_ONLY" and any(
                        row.get("external_origin", {}).get("operator_source") == deployed["external_source"]
                        and row["package_sha256"] == deployed["external_source"]["package_sha256"] for row in packages
                    ):
                        source_mode = "SOURCE_REGISTERED"
            return {"external_source_phase":source_mode, "molecules":[{k:m.get(k) for k in ("id","name","role","grade","full_inchikey","identity_hash","version_id")} for m in molecules.values()],
                    "constructs":[{k:o[k] for k in ("id","accession","type","sequence_sha256","canonical_positions")} for o in constructs],
                    "packages":packages}
    @api.post("/reviewed-source")
    async def reviewed_source(rid:UUID,request:Request):
        from .m22_external_source import admit
        return await mutate(request,lambda c:admit(c,rid))

    @api.post("/packages")
    async def create(rid:UUID,body:Package,request:Request):
        return await mutate(request,lambda c:compile_registered(c,rid,body))
    @api.get("/packages/{pid}/external-handoff")
    def external_handoff(rid:UUID,pid:UUID):
        with db.transaction() as c:
            lookup(c,rid)
            record=owned(c,rid,pid,PACKAGE)
            if record.get("external_origin"):
                return Response(get_blob(record["external_origin"]["handoff_sha256"]), media_type="application/json")
            hash_=record["package_sha256"]
            with ZipFile(BytesIO(get_blob(hash_))) as archive:
                manifest=json.loads(archive.read("manifest.json"))
            return pending(rid,pid,hash_,manifest,registered_construct_id=record["construct_id"])

    @api.get("/packages/{pid}/download")
    def download(rid:UUID,pid:UUID):
        with db.transaction() as c:
            lookup(c,rid)
            record=owned(c,rid,pid,PACKAGE)
            return Response(get_blob(record["package_sha256"]),media_type="application/zip",headers={
                "Content-Disposition":'attachment; filename="ASSIGN_Prediction_Package.zip"',
                "X-Content-SHA256":record["package_sha256"]})
    return api
