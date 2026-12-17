"""Historical two-stage D2. All local names are resolved through uploaded bytes."""
import json
import math
import re
import struct
from pathlib import PurePosixPath

from .m1_plip import AA
from .m2_prediction_results import affinity, csv_row, fasta, file_ref, json_doc, read_arrays, require, sequence_fields, sha
from .selected_pose import select_sample


def bound_pdb(raw, coords, mapping, sequence, start):
    shape,dtype,data = coords
    require(dtype=="<f4" and len(shape)>=2 and shape[-1]==3, "D2_COORDINATE_SHAPE_INVALID")
    atoms=[s for s in raw.decode("ascii").splitlines() if s.startswith(("ATOM  ","HETATM"))]
    masks=mapping["atom_pad_mask"][2].cast("f")
    tokens=mapping["atom_to_token"][2].cast("q")
    asym=mapping["asym_id"][2].cast("q")
    res=mapping["residue_index"][2].cast("q")
    w=len(asym)
    require(all(v==1 for v in masks[:len(atoms)]) and all(v==0 for v in masks[len(atoms):]) and len(atoms)>0 and len(tokens)==w*len(masks), "D2_PDB_MEMBERSHIP_MISMATCH")
    coverage=set()
    ligand=[]
    for i,s in enumerate(atoms):
        require(len(s)>=70 and int(s[6:11])==i+1,"D2_ATOM_ORDER_MISMATCH")
        p=[float(s[k:k+8]) for k in (30,38,46)]
        position=struct.unpack_from("<fff",data,i*12)
        require(all(abs(x-y)<=0.00051 for x,y in zip(p,position)),"D2_SELECTED_COORDINATE_MISMATCH")
        block=tokens[i*w:(i+1)*w].tolist()
        require(block.count(1)==1 and not any(v not in (0,1) for v in block), "D2_MAPPING_TOKEN_INVALID")
        token=block.index(1)
        chain=s[21].strip()
        n=int(s[22:26])
        if s.startswith("ATOM  "):
            aa=AA.get(s[17:20].strip())
            require(asym[token]==0 and n==start+res[token] and start<=n<start+len(sequence) and aa==sequence[n-start] and chain=="A","D2_CANONICAL_MAPPING_MISMATCH")
            coverage.add(n)
        else:
            require(asym[token]==1 and (chain,n,s[17:20].strip())==("B",1,"LIG"),"D2_LIGAND_INSTANCE_MISMATCH")
            ligand.append((i,s[12:16].strip()))
    require(bool(coverage) and bool(ligand),"D2_EMPTY_COMPLEX")
    return sorted(coverage),dict(ligand)


def d2_run(files, item, seq, context, budget):
    refs=item["assets"]
    raw=lambda key:file_ref(files,refs[key])
    row=csv_row(file_ref(files,item["catalog_row"]))
    trace,q=json_doc(raw("trace")),json_doc(raw("qc"))
    bind=trace["d2_binding"];inputs=bind["input_hashes"]
    job=trace["job_id"];seed=int(bind["seed"])
    key=q["identity"]["InChIKey"]
    require(re.fullmatch(r"[A-Z]{14}-[A-Z]{10}-[A-Z]",key) and key==row["authority_InChIKey"]==row["instantiated_InChIKey"], "D2_LIGAND_IDENTITY_MISMATCH")
    require(row["trace_sha256"]==sha(raw("trace"))==q["trace_manifest_sha256"],"D2_TRACE_HASH_MISMATCH")
    require(trace["status"]=="PASS" or trace["status"]=="COMPLETE" or trace["status"]=="WRITTEN" or trace["status"]=="TRACE_COMPLETE", "D2_TRACE_NOT_COMPLETE")
    require(job==q["job_id"]==bind["job_id"] and bind["compound"]==q["compound"]==row["molecule"] and seed==int(q["seed"])==int(row["seed"]),"D2_RUN_BINDING_MISMATCH")
    require(inputs["protein_sequence_sha256"]==sha(seq.encode())==row["sequence_sha256"] and inputs["sdf_hash"]==sha(raw("authority"))==row["sdf_sha256"],"D2_INPUT_BINDING_MISMATCH")
    require(row["pdb_sha256"]==sha(raw("structure")) and row["selected_sha256"]==sha(raw("selected"))==trace["payloads"]["selected_affinity_sample.npz"]["sha256"] and row["mapping_sha256"]==sha(raw("mapping_features.npz"))==trace["payloads"]["mapping_features.npz"]["sha256"],"D2_POSE_HASH_MISMATCH")
    for name,v in trace["payloads"].items():
        if name in refs:require(sha(raw(name))==v["sha256"] and len(raw(name))==v["size_bytes"],"D2_PAYLOAD_MISMATCH")
    qcs=q["all_samples"]
    require(len(qcs)==5 and [int(a["original_index"]) for a in qcs]==list(range(5)), "D2_FIVE_SAMPLES_REQUIRED")
    index=int(q["selected_index"])
    select_sample(qcs,index)
    require(index==int(row["selected_index"]) and q.get("selected_geometry")=="PASS" and q.get("selected_stereo")=="PASS","D2_SELECTED_QC_REQUIRED")
    selected=read_arrays(raw("selected"),budget)["coords"]
    mapping=read_arrays(raw("mapping_features.npz"),budget,retain={"atom_pad_mask","atom_to_token","asym_id","residue_index"})
    for f,t in [("atom_pad_mask","<f4"),("atom_to_token","<i8"),("asym_id","<i8"),("residue_index","<i8")]:
        require(mapping[f][1]==t,"D2_MAPPING_DTYPE_MISMATCH")
    coverage,ligand=bound_pdb(raw("structure"),selected,mapping,seq,context["canonical_start"])
    require(coverage==json.loads(row["coverage"]),"D2_COVERAGE_MISMATCH")
    trace_level="FROZEN_QC_PASS_AND_BOUND_TRACE"
    if "head1_input.npz" in refs or "head2_input.npz" in refs:
        for name in ("head1_input.npz","head2_input.npz"):
            data=read_arrays(raw(name),budget)["coords"]
            require(data[:2]==selected[:2] and data[2]==selected[2],"D2_HEAD_COORDINATE_MISMATCH")
        size=len(selected[2])
        all_data=read_arrays(raw("all_affinity_samples.npz"),budget)["coords"]
        require(all_data[0][0]==5 and len(all_data[2])==5*size and all_data[2][index*size:(index+1)*size]==selected[2],"D2_INTERNAL_SAMPLE_MISMATCH")
        require(json_doc(raw("selected_index.json"))["best_idx"]==index and json_doc(raw("sample_metadata.json"))["iptm"]==[s["iptm"] for s in qcs],"D2_SELECTION_RECEIPT_MISMATCH")
        trace_level="DIRECT_ARRAY_EQUALITY"
    else:
        require(all(q.get(k)=="PASS" for k in ("head_input_match","atom_mapping","remap_provenance")),"D2_HISTORICAL_QC_REQUIRED")
    ligqc=qcs[index] if trace_level=="DIRECT_ARRAY_EQUALITY" else q
    indices,names=ligqc["input_to_trace_atom_indices"],ligqc["input_to_atom_names"]
    require(len(indices)==len(names)==len(ligand) and len(set(indices))==len(ligand) and all(ligand.get(i)==n for i,n in zip(indices,names)),"D2_LIGAND_ATOM_MAPPING_MISMATCH")
    # The exported SDF contains the retained ligand in authority atom order.
    # Verify actual coordinates against the bound affinity-head indices.
    slines=raw("ligand").decode("utf-8").splitlines()
    require(len(slines)>4 and "V2000" in slines[3] and int(slines[3][:3])==len(indices),"D2_SELECTED_SDF_TOPOLOGY_MISMATCH")
    for line,i in zip(slines[4:4+len(indices)],indices):
        xyz=struct.unpack_from("<fff",selected[2],i*12)
        require(all(abs(float(line[axis*10:axis*10+10])-xyz[axis])<=0.000051 for axis in range(3)),"D2_SELECTED_SDF_COORDINATE_MISMATCH")
    actual=affinity(q.get("official_affinity") or q["observed_affinity"],trace["runtime"]["metadata_versions"]["boltz"])
    require(actual["raw"]["affinity_pred_value"]==q["affinity_pred_value"] and actual["ic50_like_nm"] is not None and math.isclose(actual["ic50_like_nm"],float(q["predicted_IC50_nM"]),rel_tol=0.000001),"D2_AFFINITY_UNIT_MISMATCH")
    original="input_yaml" in refs
    if original:
        declared=sequence_fields(raw("input_yaml"))
        require(sha(raw("input_yaml"))==inputs["input_yaml_hash"] and declared["sequence"]==seq,"D2_ORIGINAL_YAML_MISMATCH")
    structure_hash=sha(raw("structure"))
    if "contacts_xml" in refs:
        plip=json_doc(raw("plip_receipt"))
        require(plip["input_sha256"]==structure_hash and plip["xml_sha256"]==sha(raw("contacts_xml")) and {"hetid":"LIG","chain":"B","position":1} in plip["ligands"],"D2_HISTORICAL_PLIP_BINDING_MISMATCH")
    hashes={name:sha(file_ref(files,k)) for name,k in refs.items()}
    hashes["catalog_row"]=sha(file_ref(files,item["catalog_row"]))
    argv=trace["cli"]["argv"]
    args={k:(argv[i+1] if i+1<len(argv) and not argv[i+1].startswith("--") else True) for i,k in enumerate(argv) if k.startswith("--")}
    controls={k:args.get(k) for k in ("--model","--recycling_steps","--sampling_steps","--diffusion_samples","--step_scale","--sampling_steps_affinity","--diffusion_samples_affinity","--use_potentials","--affinity_mw_correction","--affinity_use_physical_guidance","--template","--constraints")}
    require(controls["--diffusion_samples_affinity"]=="5" and int(args["--seed"])==seed,"D2_PROTOCOL_OR_SEED_MISMATCH")
    checkpoints={PurePosixPath(a["path"]).name:a["sha256"] for a in trace["preflight"]["verified_production_assets"] if a["path"].endswith(".ckpt")}
    protocol={"core":bind["source_hashes"],"checkpoints":checkpoints,"controls":controls,"msa_sha256":inputs["raw_msa_sha256"],"model_version":trace["runtime"]["metadata_versions"]["boltz"],"max_msa_seqs":args.get("--max_msa_seqs","8192")}
    pose={"sample_index":index,"layer":"SELECTED_AFFINITY_SAMPLE_RECONSTRUCTED_COMPLEX","affinity_association":trace_level,
          "coordinates_sha256":structure_hash,"coverage":coverage,"receptor_chain":"A","ligand_chain":"B","ligand_resname":"LIG","ligand_resseq":1}
    return {"external_job_id":job,"catalog_alias":row["job_id"],"molecule_label":row["molecule"],"adapter":"HISTORICAL_D2_V1",
            "accession":context["accession"],"species":context["species"],"canonical_start":context["canonical_start"],
            "sequence":seq,"sequence_sha256":inputs["protein_sequence_sha256"],"full_inchikey":key,"smiles":q["identity"]["canonical_isomeric_smiles"],
            "seed":seed,"selected_index":index,"model_version":protocol["model_version"],"protocol":protocol,
            "original_input_expected_sha256":inputs["input_yaml_hash"],"provenance":"ORIGINAL_INPUT_VERIFIED" if original else "PARTIAL_RUN_PROVENANCE",
            "result_provenance":"HISTORICAL_RESULT_VERIFIED","affinity":actual,"confidence":{"selected_iptm":qcs[index]["iptm"],"samples_iptm":[x["iptm"] for x in qcs]},
            "confidence_scope":"AFFINITY_INTERNAL_SAMPLE","poses":[pose],"structure_stage_sha256":hashes.get("structure_stage"),
            "artifacts":hashes,"heavy_atoms":int(row["heavy_atoms"]),"limitations":["PREDICTED_ONLY","CROPPED_AFFINITY_POSE"]+(["ABOVE_HISTORICAL_56_HEAVY_ATOMS"] if int(row["heavy_atoms"])>56 else []),
            "comparison_protocol":sha(json.dumps(protocol,sort_keys=True).encode())}


def parse_d2(files, context, budget):
    require(context.get("schema")=="assign.prediction-intake.v1" and isinstance(context.get("runs"),list) and 0<len(context["runs"])<=24 and type(context.get("canonical_start")) is int and context["canonical_start"]>=1, "D2_MANIFEST_REQUIRED")
    sequence=fasta(file_ref(files,context["fasta"]))
    out=[d2_run(files,item,sequence,context,budget) for item in context["runs"]]
    require(len({r["external_job_id"] for r in out})==len(out),"DUPLICATE_D2_RUN")
    return out

