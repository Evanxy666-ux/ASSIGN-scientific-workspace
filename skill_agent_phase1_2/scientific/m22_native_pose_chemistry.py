"""Evidence for native Boltz 2.2.1 pose chemistry. All uploaded inputs are data only.

Capture the named RDKit molecule in the trusted preprocessing process. The offline
export subcommand binds that capture to one preserved CIF. No model is loaded.
"""
import hashlib
import json
import math
import re

from .experimental_cif import read_categories
from .m2_uploads import strict_json

CAPTURE = "assign.boltz.named-ligand-capture.v1"
MAP = "assign.native-pose-atom-map.v1"
SOURCE = {
    "boltz_version": "2.2.1",
    "schema_sha256": "c0dae4c89c4c4a22175a433b5a0c68860329d2a292c76224328bdde19b73b743",
    "writer_sha256": "65b7fd13f6fdd0d06c0f241a9b717529cf1bbe5e2d5fb70e1aa068400ac2f815",
}
MEMBERS = {"capture": "capture.json", "graph": "preprocessed.sdf", "map": "atom-map.json", "posed": "posed.sdf"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def installed_source():
    from importlib.metadata import distribution
    dist = distribution("boltz")
    result = {"boltz_version": dist.version}
    for field, path in (("schema_sha256", "boltz/data/parse/schema.py"), ("writer_sha256", "boltz/data/write/writer.py")):
        result[field] = sha(dist.locate_file(path).read_bytes())
    require(result == SOURCE, "BOLTZ_CAPTURE_SOURCE_REVIEW_REQUIRED")
    return result


def capture_target(target, input_bytes, *, run_id, attempt_id):
    """Call with the actual Target returned by the trusted, original native parse_yaml."""
    from rdkit import Chem, rdBase
    source = installed_source()
    input_data = input_ligand(input_bytes)
    chain_name = input_data["ligand_chain"]
    chains = [c for c in target.structure.chains if c["name"] == chain_name]
    require(len(chains) == 1 and int(chains[0]["res_num"]) == 1, "NATIVE_CAPTURE_BINDER_AMBIGUOUS")
    residue = target.structure.residues[int(chains[0]["res_idx"])]
    component = str(residue["name"])
    mol = (target.extra_mols or {}).get(component)
    require(mol is not None and 0 < mol.GetNumAtoms() <= 500, "NATIVE_CAPTURE_AUTHORITY_MISSING")
    names = [a.GetProp("name") if a.HasProp("name") else "" for a in mol.GetAtoms()]
    offset, size = int(residue["atom_idx"]), int(residue["atom_num"])
    actual = [str(a["name"]) for a in target.structure.atoms[offset:offset + size]]
    require(len(set(names)) == len(actual) == len(names) and set(names) == set(actual)
            and all(re.fullmatch(r"[A-Za-z0-9]{1,4}", name) for name in names),
            "NATIVE_CAPTURE_PREPROCESSED_ATOM_MISMATCH")
    expected = Chem.MolFromSmiles(input_data["smiles"])
    identity = Chem.MolToSmiles(mol, isomericSmiles=True)
    require(expected is not None and identity == Chem.MolToSmiles(expected)
            and all(a.GetAtomicNum() > 1 for a in mol.GetAtoms())
            and all(str(s.specified) == "Specified" for s in Chem.FindPotentialStereo(mol)),
            "NATIVE_CAPTURE_STEREO_OR_STANDARDIZATION_CHANGED_IDENTITY")
    graph = (Chem.MolToMolBlock(mol, forceV3000=True) + "$$$$\n").encode()
    return encoded({"schema": CAPTURE, **source, "rdkit_version": rdBase.rdkitVersion,
                    "run_id": run_id, "attempt_id": attempt_id, "job_id": str(target.record.id),
                    "input_yaml_sha256": sha(input_bytes), "ligand_chain": chain_name, "component": component,
                    "full_inchikey": Chem.MolToInchiKey(mol), "graph_sha256": sha(graph),
                    "named_atoms": [{"index": a.GetIdx() + 1, "name": names[a.GetIdx()],
                                     "element": a.GetSymbol().upper()} for a in mol.GetAtoms()]}), graph


def _single_sdf(raw):
    from rdkit import Chem
    require(isinstance(raw, bytes) and 0 < len(raw) <= 1_000_000, "NATIVE_CHEM_SDF_SIZE")
    pieces = raw.decode("utf-8").split("$$$$")
    require(len(pieces) == 2 and not pieces[1].strip(), "NATIVE_CHEM_SINGLE_SDF_REQUIRED")
    mol = Chem.MolFromMolBlock(pieces[0], sanitize=True, removeHs=False, strictParsing=True)
    require(mol is not None and 0 < mol.GetNumAtoms() <= 500 and all(a.GetAtomicNum() > 1 for a in mol.GetAtoms()),
            "NATIVE_CHEM_AUTHORITY_INVALID")
    return mol


def pose_material(capture_bytes, graph, cif, *, job, rank, input_sha256, smiles, ligand_chain):
    """Use genuine names and complete CIF instance coordinates, with no ligand fitting."""
    from rdkit import Chem
    require(type(rank) is int and 0 <= rank < 128 and 0 < len(cif) <= 3_000_000
            and 0 < len(capture_bytes) <= 128_000, "NATIVE_CHEM_SOURCE_SIZE_OR_RANK")
    cap = strict_json(capture_bytes)
    require(isinstance(cap, dict) and cap.get("schema") == CAPTURE
            and all(cap.get(k) == v for k, v in SOURCE.items())
            and cap.get("input_yaml_sha256") == input_sha256 and cap.get("job_id") == job
            and cap.get("graph_sha256") == sha(graph) and cap.get("ligand_chain") == ligand_chain
            and all(isinstance(cap.get(k), str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", cap[k])
                    for k in ("rdkit_version", "run_id", "attempt_id")),
            "NATIVE_CHEM_CAPTURE_SCOPE_MISMATCH")
    component = cap.get("component")
    require(isinstance(component, str) and re.fullmatch(r"[A-Za-z0-9]{1,5}", component),
            "NATIVE_CHEM_COMPONENT_INVALID")
    mol = _single_sdf(graph)
    expected = Chem.MolFromSmiles(smiles)
    require(expected is not None and Chem.MolToSmiles(expected) == Chem.MolToSmiles(mol)
            and all(str(s.specified) == "Specified" for s in Chem.FindPotentialStereo(expected))
            and cap.get("full_inchikey") == Chem.MolToInchiKey(expected), "NATIVE_CHEM_IDENTITY_CONFLICT")
    rows = cap.get("named_atoms")
    require(isinstance(rows, list) and len(rows) == mol.GetNumAtoms(), "NATIVE_CHEM_MAP_CARDINALITY")
    atoms = {}
    instances = set()
    for row in read_categories(cif, {"atom_site"}).get("atom_site", []):
        if row.get("label_asym_id") != ligand_chain:
            continue
        require(row.get("group_pdb") == "HETATM" and row.get("label_comp_id") == component
                and row.get("label_alt_id", "") == "" and row.get("pdbx_pdb_ins_code", "") == ""
                and int(row.get("pdbx_pdb_model_num") or 1) == 1
                and 0.99 <= float(row.get("occupancy", "nan")) <= 1.01, "NATIVE_CHEM_INSTANCE_AMBIGUOUS")
        instances.add((row.get("auth_asym_id"), row.get("auth_seq_id")))
        element = row["type_symbol"].upper()
        if element in ("H", "D", "T"):
            continue
        name = row["label_atom_id"]
        xyz = tuple(float(row["cartn_" + axis]) for axis in "xyz")
        require(name not in atoms and all(math.isfinite(v) for v in xyz), "NATIVE_CHEM_CIF_ATOM_AMBIGUOUS")
        atoms[name] = (element, xyz)
    require(len(instances) == 1 and all(next(iter(instances))) and len(atoms) == len(rows),
            "NATIVE_CHEM_INSTANCE_CARDINALITY")
    conformer = Chem.Conformer(len(rows))
    conformer.Set3D(True)
    used = set()
    for index, (atom, row) in enumerate(zip(mol.GetAtoms(), rows), 1):
        require(isinstance(row, dict) and type(row.get("index")) is int and row["index"] == index
                and isinstance(row.get("name"), str) and row["name"] in atoms and row["name"] not in used
                and row.get("element") == atom.GetSymbol().upper() == atoms[row["name"]][0],
                "NATIVE_CHEM_ATOM_BIJECTION_CONFLICT")
        name = row["name"]
        used.add(name)
        conformer.SetAtomPosition(index - 1, atoms[name][1])
    mol.RemoveAllConformers()
    mol.AddConformer(conformer)
    Chem.AssignStereochemistryFrom3D(mol, confId=0, replaceExistingTags=True)
    require(Chem.MolToSmiles(mol) == Chem.MolToSmiles(expected), "NATIVE_CHEM_POSE_STEREOCHEMISTRY_MISMATCH")
    posed = (Chem.MolToMolBlock(mol, forceV3000=True) + "$$$$\n").encode()
    author, number = next(iter(instances))
    return {"schema": MAP, "source": "BOLTZ_2_2_1_PREPROCESSED_NAMED_GRAPH", "job_id": job,
            "sample_index": rank, "layer": "STRUCTURE_STAGE", "run_id": cap["run_id"],
            "attempt_id": cap["attempt_id"], "input_yaml_sha256": input_sha256, "coordinates_sha256": sha(cif),
            "graph_sha256": sha(graph), "capture_sha256": sha(capture_bytes), "full_inchikey": cap["full_inchikey"],
            "instance": {"label_chain": ligand_chain, "author_chain": author, "author_seq_id": number,
                         "component": component, "model": 1}, "atoms": rows}, posed


def verify_posed_sdf(expected_sdf, supplied):
    """Permit SDF writer/version formatting differences, preserve atom order and scientific meaning."""
    from rdkit import Chem
    expected, posed = _single_sdf(expected_sdf), _single_sdf(supplied)
    require(Chem.MolToSmiles(expected) == Chem.MolToSmiles(posed) and posed.GetNumConformers() == 1
            and posed.GetConformer().Is3D(), "NATIVE_CHEM_POSED_GRAPH_MISMATCH")
    conf = posed.GetConformer()
    ref = expected.GetConformer()
    require(expected.GetNumAtoms() == posed.GetNumAtoms(), "NATIVE_CHEM_POSED_ATOM_COUNT")
    for idx, atom in enumerate(posed.GetAtoms()):
        a, b = conf.GetAtomPosition(idx), ref.GetAtomPosition(idx)
        require(atom.GetAtomicNum() == expected.GetAtomWithIdx(idx).GetAtomicNum()
                and all(math.isfinite(n) for n in a) and a.Distance(b) <= 0.001, "NATIVE_CHEM_POSED_COORDINATE_MISMATCH")
    # The mapped bond graph and atom properties must also agree in this exact order.
    def ordered_graph(m):
        return ([(a.GetAtomicNum(), a.GetIsotope(), a.GetFormalCharge(), a.GetNumRadicalElectrons())
                 for a in m.GetAtoms()], sorted((min(b.GetBeginAtomIdx(), b.GetEndAtomIdx()),
                 max(b.GetBeginAtomIdx(), b.GetEndAtomIdx()), str(b.GetBondType())) for b in m.GetBonds()))
    require(ordered_graph(expected) == ordered_graph(posed), "NATIVE_CHEM_POSED_GRAPH_ORDER_MISMATCH")
    Chem.AssignStereochemistryFrom3D(posed, confId=0, replaceExistingTags=True)
    require(Chem.MolToSmiles(expected) == Chem.MolToSmiles(posed), "NATIVE_CHEM_POSED_STEREO_MISMATCH")


def input_ligand(raw):
    """The independent capture helper also runs outside the ASSIGN Windows installation."""
    require(0 < len(raw) <= 1024 * 1024, "NATIVE_CHEM_INPUT_SIZE")
    if raw.lstrip().startswith(b"{"):
        doc = strict_json(raw)
    else:
        import yaml
        from .m22_safe_yaml_worker import decode
        doc = decode(raw, yaml)
    ligands = [entry["ligand"] for entry in doc["sequences"] if "ligand" in entry]
    require(len(ligands) == 1 and isinstance(ligands[0].get("id"), str)
            and isinstance(ligands[0].get("smiles"), str), "NATIVE_CHEM_SINGLE_LIGAND_REQUIRED")
    return {"ligand_chain": ligands[0]["id"], "smiles": ligands[0]["smiles"]}


def verify_material(args):
    import base64
    raw = {k: base64.b64decode(v, validate=True) for k, v in args["raw"].items()}
    expected, derived = pose_material(raw["capture"], raw["graph"], raw["cif"], **args["scope"])
    require(args["expected_key"] == expected["full_inchikey"] and args["run_id"] == expected["run_id"]
            and args["attempt_id"] == expected["attempt_id"], "NATIVE_CHEM_REVIEWED_IDENTITY_CONFLICT")
    doc = strict_json(raw["map"])
    require(doc == {**expected, "posed_sdf_sha256": sha(raw["posed"])} and type(doc["sample_index"]) is int
            and type(doc["instance"]["model"]) is int
            and all(type(row["index"]) is int for row in doc["atoms"]), "NATIVE_CHEM_POSE_MAP_CONFLICT")
    verify_posed_sdf(derived, raw["posed"])
    return {"schema": MAP, "source": expected["source"], "status": "REVIEWED_INPUT_GRAPH_AND_POSE_BINDING",
            **{k:expected[k] for k in ("sample_index", "coordinates_sha256", "input_yaml_sha256",
               "run_id", "attempt_id", "full_inchikey", "instance", "capture_sha256", "graph_sha256")},
            "map_sha256": sha(raw["map"]), "posed_sdf_sha256": sha(raw["posed"]),
            "named_heavy_atoms": len(expected["atoms"])}


def export_pose(directory, *, input_path, capture_path, graph_path, cif_path, rank):
    """Write derived files only to a new directory. Preserve all source files byte-for-byte."""
    from pathlib import Path
    paths = [Path(p) for p in (input_path, capture_path, graph_path, cif_path)]
    for path, limit in zip(paths, (1024*1024, 128000, 1000000, 3000000)):
        require(path.is_file() and 0 < path.stat().st_size <= limit, "NATIVE_CHEM_SOURCE_SIZE_OR_RANK")
    input_raw, capture, graph, cif = (p.read_bytes() for p in paths)
    job = strict_json(capture)["job_id"]
    require(paths[3].name == f"{job}_model_{rank}.cif", "NATIVE_CHEM_CIF_FILENAME_MISMATCH")
    doc, posed = pose_material(capture, graph, cif, job=job, rank=rank, input_sha256=sha(input_raw),
                               **input_ligand(input_raw))
    mapped = encoded({**doc, "posed_sdf_sha256": sha(posed)})
    directory = Path(directory)
    directory.mkdir(exist_ok=False)
    for name, raw in (("capture",capture), ("graph",graph), ("posed",posed), ("map",mapped)):
        (directory / MEMBERS[name]).write_bytes(raw)
    return {"sample_index": rank, "member": MEMBERS["posed"], "sha256": sha(posed),
            "coordinates_sha256": sha(cif), "map_member": MEMBERS["map"], "map_sha256": sha(mapped),
            "capture_member": MEMBERS["capture"], "graph_member": MEMBERS["graph"]}


def main():
    import argparse
    import sys
    parser = argparse.ArgumentParser(description="Bind a captured native Boltz ligand to the original ranked CIF.")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("verify")
    export = commands.add_parser("export")
    for flag in ("input", "capture", "graph", "cif", "output"):
        export.add_argument("--" + flag, required=True)
    export.add_argument("--rank", type=int, required=True)
    args = parser.parse_args()
    try:
        if args.action == "verify":
            raw = sys.stdin.buffer.read(9_000_001)
            require(0 < len(raw) <= 9_000_000, "NATIVE_CHEM_REQUEST_TOO_LARGE")
            result = verify_material(strict_json(raw))
        else:
            result = export_pose(args.output, input_path=args.input, capture_path=args.capture,
                                 graph_path=args.graph, cif_path=args.cif, rank=args.rank)
    except (ValueError, TypeError, AttributeError, IndexError, KeyError, UnicodeError) as exc:
        code = str(exc)
        result = {"error": code if re.fullmatch("[A-Z][A-Z0-9_]{1,84}", code) else "NATIVE_CHEM_EVIDENCE_INVALID"}
        print(json.dumps(result))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
