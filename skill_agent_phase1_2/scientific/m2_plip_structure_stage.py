"""Bind a D2 structure-stage instance to its own coordinates and authority-ordered ligand graph."""
import csv
import io
import json
import math
from pathlib import PurePosixPath

from .experimental_cif import read_categories
from .m1_plip import AA
from .m2_plip_qualification import require,sha

LAYER="STRUCTURE_STAGE_MODEL_0"
VERSION="assign.d2.structure-stage-instance.v1"


def check_stage_receipt(assets,read,trace,qc):
    keys=[k for k in ("stage_transfer_receipt","stage_recovery_receipt") if k in assets]
    require(len(keys)==1,"PLIP_STAGE_RUN_RECEIPT_REQUIRED")
    raw=read(assets[keys[0]])
    require(len(raw)<=4_000_000 and sha(raw)==assets[keys[0]],"PLIP_STAGE_RUN_RECEIPT_MISMATCH")
    is_transfer=keys[0]=="stage_transfer_receipt"
    rows=list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))) if is_transfer else json.loads(raw)["files"]
    require(0<len(rows)<=10000,"PLIP_STAGE_RECEIPT_LIMIT")
    job=trace["job_id"]
    attempt=trace["attempt"]
    require(job==qc["job_id"] and int(trace["d2_binding"]["seed"])==int(qc["seed"]),"PLIP_STAGE_JOB_OR_SEED_MISMATCH")
    selected=[]
    for row in rows:
        parts=PurePosixPath(row["path"]).parts
        if any(parts[i:i+2]==(job,attempt) for i in range(len(parts)-1)):
            selected.append(row)
    for key in ("structure_stage","trace","qc"):
        matches=[r for r in selected if r["sha256"]==assets[key]]
        require(len(matches)==1,"PLIP_STAGE_JOB_RECEIPT_MISMATCH")
        row=matches[0]
        if is_transfer:
            require(row["status"]=="MATCH" and row["local_sha256"]==row["sha256"] and
                    int(row["local_size"])==len(read(assets[key])) and (not row["size"] or int(row["size"])==int(row["local_size"])),"PLIP_STAGE_TRANSFER_MISMATCH")
        if key=="structure_stage":
            require(row["path"].endswith("_model_0.cif") and "/10_future_outputs/" in "/"+row["path"],"PLIP_STAGE_MODEL_LEVEL_MISMATCH")
    return {"receipt_sha256":assets[keys[0]],"source_type":keys[0],"job_id":job,"attempt":attempt,"seed":int(qc["seed"])}


def from_selected(pose,molecule,read):
    require(pose.get("source_type")=="M2_HISTORICAL_D2" and pose.get("layer")=="SELECTED_AFFINITY_SAMPLE_RECONSTRUCTED_COMPLEX"
            and pose["molecule_id"]==molecule.get("id") and pose.get("ligand_inchikey")==molecule.get("full_inchikey")
            and pose.get("identity_hash")==molecule.get("identity_hash") and molecule.get("canonical_isomeric_smiles"),
            "PLIP_STAGE_IDENTITY_BINDING_REQUIRED")
    assets=pose["artifacts"]
    raw=read(assets["structure_stage"])
    trace=json.loads(read(assets["trace"]))
    qc=json.loads(read(assets["qc"]))
    source=check_stage_receipt(assets,read,trace,qc)
    require(source["job_id"]==pose["external_job_id"] and source["seed"]==pose["seed"]
            and int(qc["selected_index"])==pose["selected_index"] and qc["trace_manifest_sha256"]==assets["trace"]
            and trace["d2_binding"]["input_hashes"]["sdf_hash"]==assets["authority"] and
            qc["identity"]["InChIKey"]==pose["ligand_inchikey"],"PLIP_STAGE_PROVENANCE_DRIFT")
    require(sha(raw)==assets["structure_stage"] and len(raw)<=3_000_000,"PLIP_STAGE_CONTENT_MISMATCH")
    q=qc if "input_to_atom_names" in qc else qc["all_samples"][pose["selected_index"]]
    names=q["input_to_atom_names"]
    require(isinstance(names,list) and 0<len(names)<=500 and len(set(names))==len(names),"PLIP_STAGE_LIGAND_MAP_REQUIRED")
    rows=read_categories(raw,{"atom_site"})["atom_site"]
    receptor={}
    ligands={}
    for r in rows:
        require(r.get("pdbx_pdb_model_num","1")=="1","PLIP_EXACTLY_ONE_MODEL_REQUIRED")
        if r["type_symbol"].upper() in {"H","D","T"}:continue
        if r["group_pdb"]=="ATOM" and r["auth_asym_id"]==pose["protein_chain"] and r["label_atom_id"]=="CA":
            pos=int(r["label_seq_id"])
            require(pos not in receptor and not r["pdbx_pdb_ins_code"],"PLIP_STAGE_RECEPTOR_MAP_AMBIGUOUS")
            receptor[pos]=(r["auth_asym_id"],int(r["auth_seq_id"]),AA.get(r["label_comp_id"]))
        if r["group_pdb"]=="HETATM":
            key=(r["auth_asym_id"],int(r["auth_seq_id"]),r["pdbx_pdb_ins_code"],r.get("auth_comp_id") or r["label_comp_id"])
            name=r["label_atom_id"]
            group=ligands.setdefault(key,{})
            require(name not in group and not r.get("label_alt_id") and .99<=float(r["occupancy"])<=1.01,
                    "PLIP_STAGE_LIGAND_AMBIGUOUS_OR_PARTIAL")
            group[name]=(r["type_symbol"].upper(),tuple(float(r["cartn_"+k]) for k in "xyz"))
    matches=[(key,atoms) for key,atoms in ligands.items() if set(atoms)==set(names)]
    require(len(matches)==1 and not matches[0][0][2],"PLIP_STAGE_INSTANCE_MAP_AMBIGUOUS")
    (chain,seqid,ins,resname),lig=matches[0]
    sequence=pose["sequence"]
    require(sha(sequence.encode())==pose["sequence_sha256"] and len(sequence)==len(pose["canonical_positions"]) and
            sorted(receptor)==list(range(1,len(sequence)+1)) and
            all(receptor[i][2]==sequence[i-1] for i in receptor),"PLIP_STAGE_CONSTRUCT_MAPPING_MISMATCH")
    mapping=[{"chain":receptor[i][0],"auth_seq_id":receptor[i][1],"insertion_code":"","aa":aa,"canonical_position":pos}
             for i,(pos,aa) in enumerate(zip(pose["canonical_positions"],sequence),1)]
    require(all(type(m["canonical_position"]) is int for m in mapping) and len({m["canonical_position"] for m in mapping})==len(mapping)
            and len({(m["chain"],m["auth_seq_id"]) for m in mapping})==len(mapping),"PLIP_STAGE_CANONICAL_MAPPING_AMBIGUOUS")
    lines=read(assets["ligand"]).decode("utf-8").splitlines()
    require(len(lines)>len(names)+4 and "V2000" in lines[3] and int(lines[3][:3])==len(names) and "M  END" in lines,"PLIP_STAGE_SOURCE_SDF_INVALID")
    lines=lines[:lines.index("M  END")+1]
    lines[0]="ASSIGN structure-stage coordinate derivative"
    for i,name in enumerate(names,4):
        element,xyz=lig[name]
        require(lines[i][31:34].strip().upper()==element and all(math.isfinite(x) and -999.9999<=x<=9999.9999 for x in xyz),
                "PLIP_STAGE_ATOM_ELEMENT_OR_COORDINATE_MISMATCH")
        lines[i]="".join(f"{x:10.4f}" for x in xyz)+lines[i][30:]
    sdf=("\n".join([*lines,"$$$$",""])).encode()
    source.update(structure_stage_sha256=assets["structure_stage"],frame_mapping_sha256=assets["mapping_features.npz"],
                  authority_sha256=assets["authority"],selected_sdf_sha256=assets["ligand"],qc_sha256=assets["qc"],
                  trace_sha256=assets["trace"],derived_stage_sdf_sha256=sha(sdf),atom_name_order=names)
    doc={**pose,"layer":LAYER,"format":"mmcif","coordinates_sha256":assets["structure_stage"],
         "technical_validation":True,"affinity_association":"RUN_ONLY","selected_sample_binding":None,"selected_index":None,
         "source_selected_pose_id":pose["id"],"mapping":mapping,"coverage":[s["canonical_position"] for s in mapping],
         "ligand_instance":{"chain":chain,"resseq":seqid,"resname":resname,"insertion_code":ins,"model":1},
         "artifacts":{"structure":assets["structure_stage"],"ligand":sha(sdf)},"coordinate_source":source}
    doc.pop("id",None)
    payload={"structure_format":"mmcif","structure_text":raw.decode("utf-8"),"ligand_sdf":sdf.decode("utf-8"),
             "ligand_smiles":molecule["canonical_isomeric_smiles"],"protein_chain":pose["protein_chain"],"ligand_chain":chain,
             "ligand_resname":resname,"ligand_resseq":seqid,"canonical_sequence":sequence,"canonical_start":1}
    return doc,payload,dict(enumerate(mapping,1)),sdf

