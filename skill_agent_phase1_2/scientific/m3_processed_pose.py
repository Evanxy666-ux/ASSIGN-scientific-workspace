"""Bind a structure-stage Boltz ligand to its archived atom graph and selected model CIF."""
import io
import json
import math
import pickletools
import re
import sys
from itertools import islice
from pathlib import Path
from zipfile import ZipFile

from .m2_plip_qualification import require as check, sha
from .m2_uploads import Expansion, strict_json, zip_members
from .m22_native_pose_chemistry import input_ligand

MAX = 128 * 1024 * 1024
VERSION = "assign.m3.processed-graph-pose.v1"


def unique(values, reason):
    values = list(values)
    check(len(values) == 1, reason)
    return values[0]


def archive(raw):
    check(0 < len(raw) <= MAX, "M3_ARCHIVE_SIZE_INVALID")
    with ZipFile(io.BytesIO(raw)) as z:
        check(sum(item.file_size for item in z.infolist()) <= MAX, "M3_ARCHIVE_EXPANSION_LIMIT")
        return dict(zip_members(z, Expansion()))


def safe_rdkit_bytes(raw,component):
    check(0<len(raw)<=1024*1024,"PICKLE_WRAPPER_SIZE")
    expected="PROTO FRAME EMPTY_DICT MEMOIZE SHORT_BINUNICODE MEMOIZE SHORT_BINUNICODE MEMOIZE SHORT_BINUNICODE MEMOIZE STACK_GLOBAL MEMOIZE BINBYTES MEMOIZE TUPLE1 MEMOIZE REDUCE MEMOIZE EMPTY_DICT MEMOIZE TUPLE1 MEMOIZE BUILD SETITEM STOP".split()
    ops=list(islice(pickletools.genops(raw),len(expected)+1))
    check([op.name for op,_,_ in ops]==expected and ops[0][1]==4 and ops[1][1]==len(raw)-11 and
          ops[-1][2]+1==len(raw) and [ops[i][1] for i in (4,6,8)]==[component,"rdkit.Chem.rdchem","Mol"],
          "UNSUPPORTED_MOLECULE_WRAPPER")
    data=ops[12][1]
    check(isinstance(data,bytes) and 0<len(data)<1024*1024,"INVALID_RDKIT_BINARY")
    # Explicit, preselected RDKit binary parser. No Python pickle operations are executed.
    return data

def safe_array(raw):
    import numpy as np
    stream=io.BytesIO(raw)
    version=np.lib.format.read_magic(stream)
    readers={(1,0):np.lib.format.read_array_header_1_0,(2,0):np.lib.format.read_array_header_2_0}
    check(version in readers,"UNKNOWN_ARRAY_HEADER")
    shape,_,dtype=readers[version](stream,max_header_size=64*1024)
    check(len(shape)==1 and type(shape[0]) is int and 0<=shape[0]<=2_000_000 and not dtype.hasobject and
          dtype.names and dtype.itemsize>0 and shape[0]*dtype.itemsize==len(raw)-stream.tell(),"UNSAFE_OR_INVALID_NPY_ARRAY")
    return np.frombuffer(raw,dtype=dtype,count=shape[0],offset=stream.tell())

def structures(npz):
    with ZipFile(io.BytesIO(npz)) as z:
        entries=z.infolist()
        check(len(entries)<=256 and len({e.filename for e in entries})==len(entries) and
              sum(e.file_size for e in entries)<=MAX,"INVALID_STRUCTURE_NPZ")
        result={}
        for name in ("chains","residues","atoms","bonds"):
            key=name+".npy"
            check(key in z.namelist() and z.getinfo(key).file_size<=48*1024*1024,"STRUCTURE_ARRAY_MISSING_OR_TOO_LARGE")
            result[name]=safe_array(z.read(key))
        return result

def mapped_pose(pkl,npz,cif,ligand_chain,shape,smiles,inchikey):
    from rdkit import Chem
    from . import experimental_cif, m22_native_stereo as stereo, m22_native_pose_chemistry as chemistry
    a=structures(npz)
    string=lambda x:x.decode("ascii") if isinstance(x,bytes) else str(x)
    chain=unique((r for r in a["chains"] if string(r["name"])==ligand_chain),"PROCESSED_LIGAND_CHAIN_AMBIGUOUS")
    ri=int(chain["res_idx"])
    check(int(chain["res_num"])==1 and 0<=ri<len(a["residues"]),"PROCESSED_LIGAND_RESIDUE_AMBIGUOUS")
    residue=a["residues"][ri]
    component=string(residue["name"])
    check(component==shape["resname"] and re.fullmatch(r"[A-Za-z0-9]{1,5}",component),"LIGAND_COMPONENT_MISMATCH")
    off=int(residue["atom_idx"]); n=int(residue["atom_num"])
    check(0<=off and 0<n<=500 and off+n<=len(a["atoms"]) and int(chain["atom_idx"])==off and int(chain["atom_num"])==n,
          "PROCESSED_LIGAND_SLICE_INVALID")
    names=[string(x["name"]) for x in a["atoms"][off:off+n]]
    check(len(set(names))==n,"PROCESSED_ATOM_NAMES_AMBIGUOUS")
    rdbytes=safe_rdkit_bytes(pkl,component)
    graph=Chem.Mol(rdbytes)
    check(graph is not None and graph.GetNumAtoms()==n,"ARCHIVED_RDKIT_GRAPH_INVALID")
    Chem.SanitizeMol(graph)
    reference=Chem.MolFromSmiles(smiles)
    check(reference is not None and Chem.MolToInchiKey(graph)==Chem.MolToInchiKey(reference)==inchikey and
          Chem.MolToSmiles(graph)==Chem.MolToSmiles(reference) and
          all(a.GetAtomicNum()>1 for a in graph.GetAtoms()) and
          all(str(v.specified)=="Specified" for v in Chem.FindPotentialStereo(graph)),"SOURCE_IDENTITY_OR_STEREO_MISMATCH")
    atom_names=[a.GetProp("name") if a.HasProp("name") else "" for a in graph.GetAtoms()]
    check(all(re.fullmatch(r"[A-Za-z0-9]{1,4}",name) for name in atom_names) and len(set(atom_names))==n and
          set(atom_names)==set(names),"ORIGINAL_NAMED_GRAPH_UNAVAILABLE")
    by_name={name:off+i for i,name in enumerate(names)}
    indices=[by_name[name] for name in atom_names]
    ids=set(indices)
    order=("OTHER","SINGLE","DOUBLE","TRIPLE","AROMATIC","COVALENT")
    processed={}
    for row in a["bonds"]:
        left,right,t=int(row["atom_1"]),int(row["atom_2"]),int(row["type"])
        if left not in ids and right not in ids:continue
        pair=tuple(sorted((left,right)))
        check(left in ids and right in ids and pair not in processed and 0<t<5,"COVALENT_OR_AMBIGUOUS_PROCESSED_GRAPH")
        processed[pair]=order[t]
    graph_bonds={tuple(sorted((indices[b.GetBeginAtomIdx()],indices[b.GetEndAtomIdx()]))):str(b.GetBondType()) for b in graph.GetBonds()}
    check(graph_bonds==processed,"PROCESSED_FULL_BOND_GRAPH_MISMATCH")
    xyz={}; sites=set()
    for row in experimental_cif.read_categories(cif,{"atom_site"})["atom_site"]:
        if row.get("label_asym_id")!=ligand_chain:continue
        check(row["group_pdb"]=="HETATM" and row["label_comp_id"]==component and row["auth_asym_id"]==shape["chain"] and
              int(row["auth_seq_id"])==shape["resseq"] and int(row.get("pdbx_pdb_model_num") or 1)==shape["model"]==1 and
              not row.get("label_alt_id") and not row.get("pdbx_pdb_ins_code") and .99<=float(row["occupancy"])<=1.01,
              "CIF_LIGAND_INSTANCE_OR_OCCUPANCY_AMBIGUOUS")
        el=row["type_symbol"].upper()
        if el in {"D","H","T"}:continue
        name=row["label_atom_id"]; site=row["id"]
        coords=tuple(float(row["cartn_"+axis]) for axis in "xyz")
        check(site and site not in sites and name not in xyz and all(math.isfinite(v) for v in coords),"CIF_LIGAND_ATOM_AMBIGUOUS")
        xyz[name]=(el,coords,site);sites.add(site)
    check(set(xyz)==set(atom_names),"CIF_ATOM_NAMES_OR_CARDINALITY_MISMATCH")
    result=Chem.Mol(graph)
    conf=Chem.Conformer(n);conf.Set3D(True)
    mapping=[]
    for i,name in enumerate(atom_names):
        atom=result.GetAtomWithIdx(i)
        el,pos,site=xyz[name]
        check(atom.GetSymbol().upper()==el,"CIF_ATOM_ELEMENT_MISMATCH")
        conf.SetAtomPosition(i,pos)
        mapping.append(dict(rdkit_index=i,processed_structure_index=indices[i],name=name,element=el,
                            formal_charge=atom.GetFormalCharge(),isotope=atom.GetIsotope(),cif_atom_site_id=site,xyz=pos))
    result.RemoveAllConformers();result.AddConformer(conf)
    posed,review=stereo.coordinate_stereo(result)
    check(review["status"]=="MATCH","POSE_STEREO_"+review["status"])
    sdf=(Chem.MolToMolBlock(posed,forceV3000=True)+"$$$$\n").encode()
    chemistry.verify_posed_sdf((Chem.MolToMolBlock(result,forceV3000=True)+"$$$$\n").encode(),sdf)
    back=Chem.MolFromMolBlock(sdf.decode().split("$$$$")[0],removeHs=False,strictParsing=True)
    check(back and back.GetNumAtoms()==n and Chem.MolToInchiKey(back)==inchikey and
          all(math.dist(tuple(back.GetConformer().GetAtomPosition(i)),xyz[name][1])<=.001 for i,name in enumerate(atom_names)),
          "POSED_SDF_ROUNDTRIP_MISMATCH")
    return sdf,{"rdkit_binary_sha256":sha(rdbytes),"component":component,"atoms":mapping,"bond_count":len(processed),
                "stereo":review,"posed_sdf_sha256":sha(sdf),"coordinate_source_sha256":sha(cif)}


def source_binding(run, pose):
    spec = run["registered_specification"]
    custody = run["m3_output_custody"]
    sample = unique((s for s in run["poses"] if s.get("pose_id") == pose["id"]), "M3_REGISTERED_SAMPLE_REQUIRED")
    check(run["research_id"] == pose["research_id"] and run["adapter"] == "BOLTZ_NATIVE_V1"
          and run["result_binding"] == "M3_CLOUD_TRANSPORT_BOUND_OUTPUT" and run["model_version"] == "2.2.1"
          and pose["source_type"] == "M2_STANDARD_BOLTZ" and pose["scope_type"] == "M2_PREDICTION"
          and pose["geometry_qualification"] == "QUALIFIED" and pose["layer"] == sample["layer"] == "STRUCTURE_STAGE"
          and pose["qualifications"]["plip"] == "POSED_SDF_REQUIRED" and "ligand" not in pose["artifacts"],
          "M3_REGISTERED_STRUCTURE_STAGE_REQUIRED")
    check(run["executed_seed"] == spec["requested_seed"] and run["molecule_id"] == pose["molecule_id"] == spec["molecule_id"]
          and run["identity_hash"] == pose["identity_hash"] and run["full_inchikey"] == pose["ligand_inchikey"]
          and run["construct_id"] == pose["construct_id"] == spec["construct_id"] and run["accession"] == pose["accession"]
          and pose["prediction_signature"] == run["import_signature"] and run["sequence"] == pose["sequence"]
          and run["sequence_sha256"] == pose["sequence_sha256"] == sha(pose["sequence"].encode())
          and pose["sample_index"] == sample["sample_index"]
          and pose["coordinates_sha256"] == sample["coordinates_sha256"] == pose["artifacts"]["coordinates"]
          and run["artifacts"]["input_yaml"] == pose["artifacts"]["input_yaml"], "M3_REGISTERED_SAMPLE_MISMATCH")
    return {"algorithm": VERSION, "research_id": pose["research_id"], "run_id": run["id"], "pose_id": pose["id"],
            "molecule_id": pose["molecule_id"], "identity_hash": pose["identity_hash"], "full_inchikey": run["full_inchikey"],
            "construct_id": pose["construct_id"], "sequence_sha256": pose["sequence_sha256"],
            "job_id": custody["job_id"], "attempt_id": custody["attempt_id"], "approved_plan_sha256": custody["approved_plan_sha256"],
            "result_bundle_sha256": custody["result_bundle_sha256"], "input_package_sha256": spec["package_sha256"],
            "input_manifest_sha256": spec["manifest_sha256"], "input_yaml_sha256": pose["artifacts"]["input_yaml"],
            "executed_seed": run["executed_seed"], "sample_index": pose["sample_index"],
            "coordinate_source_sha256": pose["coordinates_sha256"]}


def derive(run, pose, molecule, result_zip, package_zip):
    from rdkit import Chem
    source = source_binding(run, pose)
    check(molecule["id"] == source["molecule_id"] and molecule["identity_hash"] == source["identity_hash"]
          and molecule["full_inchikey"] == source["full_inchikey"], "PLIP_REGISTERED_IDENTITY_MISMATCH")
    check(sha(result_zip) == source["result_bundle_sha256"] and sha(package_zip) == source["input_package_sha256"],
          "M3_ORIGINAL_ARCHIVE_MISMATCH")
    result = archive(result_zip)
    manifest = strict_json(result.pop("m3-result-manifest.json"))
    check(manifest["job_id"] == source["job_id"] and manifest["attempt_id"] == source["attempt_id"]
          and manifest["executed_seed"] == source["executed_seed"] and manifest["boltz_version"] == run["model_version"]
          and manifest["members"] == {name: sha(raw) for name, raw in result.items()}, "M3_RESULT_MEMBER_MISMATCH")
    package = archive(package_zip)
    spec = strict_json(package["manifest.json"])
    sums = "".join(f"{sha(raw)}  {name}\n" for name, raw in sorted(package.items()) if name != "checksums.sha256")
    check(sums.encode() == package["checksums.sha256"] and sha(package["manifest.json"]) == source["input_manifest_sha256"]
          and spec["protocol"] == "STANDARD" and spec["seed"] == source["executed_seed"]
          and spec["member_hashes"] == {n: sha(v) for n, v in package.items() if n not in {"manifest.json", "checksums.sha256"}}
          and sha(package["input.yaml"]) == source["input_yaml_sha256"], "M3_INPUT_PACKAGE_MISMATCH")
    ligand = input_ligand(package["input.yaml"])
    identities = [Chem.MolFromSmiles(s) for s in (ligand["smiles"], molecule["smiles"], run["smiles"], pose["canonical_isomeric_smiles"])]
    check(all(m and len(Chem.GetMolFrags(m)) == 1 and Chem.MolToInchiKey(m) == source["full_inchikey"] for m in identities)
          and len({Chem.MolToSmiles(m) for m in identities}) == 1, "M3_APPROVED_LIGAND_MISMATCH")
    suffixes = {"graph": "processed/mols/input.pkl", "structure": "processed/structures/input.npz",
                "record": "processed/records/input.json", "manifest": "processed/manifest.json",
                "coordinates": f"predictions/input/input_model_{pose['sample_index']}.cif"}
    names = {key: unique((name for name in result if name == suffix or name.endswith("/" + suffix)),
                         "M3_MISSING_OR_AMBIGUOUS_MODEL_MEMBER") for key, suffix in suffixes.items()}
    check(len({name[:-len(suffixes[key])] for key, name in names.items()}) == 1, "M3_MODEL_DIRECTORY_MISMATCH")
    members = {key: result[name] for key, name in names.items()}
    record = strict_json(members["record"])
    check(record["id"] == "input" and [r for r in strict_json(members["manifest"])["records"] if r["id"] == "input"] == [record]
          and sha(members["coordinates"]) == source["coordinate_source_sha256"], "M3_PROCESSED_MODEL_MISMATCH")
    sdf, mapping = mapped_pose(members["graph"], members["structure"], members["coordinates"], ligand["ligand_chain"],
                               pose["ligand_instance"], ligand["smiles"], source["full_inchikey"])
    return sdf, {"source": source, "original_posed_sdf": False, "coordinate_layer": "STRUCTURE_STAGE",
                 "members": {k: {"name": n, "sha256": sha(result[n])} for k, n in names.items()}, "mapping": mapping}


def main(directory):
    args = strict_json((directory / "input.json").read_bytes())
    sdf, proof = derive(args["run"], args["pose"], args["molecule"], (directory / "result.zip").read_bytes(),
                        (directory / "package.zip").read_bytes())
    (directory / "ligand.sdf").write_bytes(sdf)
    (directory / "proof.json").write_text(json.dumps(proof, sort_keys=True, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]))
    except Exception as error:
        reason = str(error)
        print(reason if re.fullmatch(r"[A-Z][A-Z0-9_]{2,95}", reason) else "M3_PROCESSED_POSE_INVALID")
        sys.exit(1)
