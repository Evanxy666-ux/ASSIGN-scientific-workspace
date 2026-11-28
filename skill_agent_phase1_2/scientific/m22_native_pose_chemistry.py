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
from .m22_native_stereo import (StereoReviewError, capture_indices, coordinate_stereo,
                                replay_coverage, sdf_declarations)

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


def capture_target(target, input_bytes, *, run_id, attempt_id, stage3b=False):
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
    # RDKit may set computed properties during serialization and stereo assignment.
    mol = Chem.Mol(mol)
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
    captured = {"schema": CAPTURE, **source, "rdkit_version": rdBase.rdkitVersion,
                    "run_id": run_id, "attempt_id": attempt_id, "job_id": str(target.record.id),
                    "input_yaml_sha256": sha(input_bytes), "ligand_chain": chain_name, "component": component,
                    "full_inchikey": Chem.MolToInchiKey(mol), "graph_sha256": sha(graph),
                    "named_atoms": [{"index": a.GetIdx() + 1, "name": names[a.GetIdx()],
                                     "element": a.GetSymbol().upper()} for a in mol.GetAtoms()]}
    if stage3b:
        require(0 <= offset and offset + size <= len(target.structure.atoms)
                and int(chains[0]["atom_idx"]) == offset and int(chains[0]["atom_num"]) == size,
                "NATIVE_CAPTURE_INSTANCE_ROWS")
        indices, topology, coverage = capture_indices(target, mol, names, offset)
        for atom, row, structure_index in zip(mol.GetAtoms(), captured["named_atoms"], indices):
            row.update(rdkit_index=atom.GetIdx(), residue_atom_index=structure_index - offset,
                       structure_index=structure_index, formal_charge=atom.GetFormalCharge())
        captured.update(evidence_version=2, structure_atom_offset=offset, preprocessed_bonds=topology,
                        constraint_coverage=coverage, residue_row=int(chains[0]["res_idx"]),
                        asym_id=int(chains[0]["asym_id"]))
    return encoded(captured), graph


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
    version = cap.get("evidence_version", 1)
    require(type(version) is int and version in (1, 2), "NATIVE_CHEM_VERSION_UNREVIEWED")
    component = cap.get("component")
    require(isinstance(component, str) and re.fullmatch(r"[A-Za-z0-9]{1,5}", component),
            "NATIVE_CHEM_COMPONENT_INVALID")
    mol = _single_sdf(graph)
    expected = Chem.MolFromSmiles(smiles)
    require(expected is not None and Chem.MolToSmiles(expected) == Chem.MolToSmiles(mol)
            and all(str(s.specified) == "Specified" for s in Chem.FindPotentialStereo(expected))
            and cap.get("full_inchikey") == Chem.MolToInchiKey(expected), "NATIVE_CHEM_IDENTITY_CONFLICT")
    rows = cap.get("named_atoms")
    require(isinstance(rows, list) and len(rows) == mol.GetNumAtoms() and all(isinstance(r, dict) for r in rows),
            "NATIVE_CHEM_MAP_CARDINALITY")
    if version == 2:
        offset = cap.get("structure_atom_offset")
        global_rows = [r.get("structure_index") for r in rows]
        require(type(offset) is int and offset >= 0 and all(type(i) is int for i in global_rows)
                and set(global_rows) == set(range(offset, offset + len(rows)))
                and all(type(r.get("rdkit_index")) is int and r["rdkit_index"] == i
                        and type(r.get("residue_atom_index")) is int and r["residue_atom_index"] == global_rows[i]-offset
                        and type(r.get("formal_charge")) is int
                        and r["formal_charge"] == mol.GetAtomWithIdx(i).GetFormalCharge()
                        for i,r in enumerate(rows)), "NATIVE_CHEM_CAPTURE_ROW_INVALID")
        topology = [{"rdkit_bond_index": b.GetIdx(), "structure_indices":sorted((global_rows[b.GetBeginAtomIdx()],
                     global_rows[b.GetEndAtomIdx()])), "bond_type":str(b.GetBondType())} for b in mol.GetBonds()]
        require(encoded(cap.get("preprocessed_bonds")) == encoded(topology) and isinstance(cap.get("constraint_coverage"), dict),
                "NATIVE_CHEM_CAPTURE_TOPOLOGY_INVALID")
        coverage = cap["constraint_coverage"]
        require(encoded(replay_coverage(mol, global_rows, coverage)) == encoded(coverage), "NATIVE_CHEM_COVERAGE_CONFLICT")
    atoms = {}
    site_ids = set()
    instances = set()
    for row in read_categories(cif, {"atom_site"}).get("atom_site", []):
        site_id = row.get("id")
        if version == 2:
            require(isinstance(site_id,str) and 0 < len(site_id) <= 64 and site_id not in site_ids,
                    "NATIVE_CHEM_CIF_ATOM_SITE_ID_AMBIGUOUS")
            site_ids.add(site_id)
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
        atoms[name] = (element, xyz, site_id)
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
        if version == 2:
            row["cif_atom_site_id"] = atoms[name][2]
    mol.RemoveAllConformers()
    mol.AddConformer(conformer)
    audit = {}
    if version == 2:
        mol, review = coordinate_stereo(mol)
        audit = {"evidence_version": 2, "stereo_review": review, "constraint_coverage": cap["constraint_coverage"]}
        if review["status"] != "MATCH":
            raise StereoReviewError({**review, "run_id":cap["run_id"], "attempt_id":cap["attempt_id"],
                                    "sample_index":rank, "capture_sha256":sha(capture_bytes),
                                    "graph_sha256":sha(graph), "coordinates_sha256":sha(cif)})
    else:
        Chem.AssignStereochemistryFrom3D(mol, confId=0, replaceExistingTags=True)
    require(Chem.MolToSmiles(mol) == Chem.MolToSmiles(expected), "NATIVE_CHEM_POSE_STEREOCHEMISTRY_MISMATCH")
    posed = (Chem.MolToMolBlock(mol, forceV3000=True) + "$$$$\n").encode()
    if version == 2:
        audit["sdf_stereo_declarations"] = sdf_declarations(posed)
    author, number = next(iter(instances))
    return {"schema": MAP, "source": "BOLTZ_2_2_1_PREPROCESSED_NAMED_GRAPH", "job_id": job,
            "sample_index": rank, "layer": "STRUCTURE_STAGE", "run_id": cap["run_id"],
            "attempt_id": cap["attempt_id"], "input_yaml_sha256": input_sha256, "coordinates_sha256": sha(cif),
            "graph_sha256": sha(graph), "capture_sha256": sha(capture_bytes), "full_inchikey": cap["full_inchikey"],
            "instance": {"label_chain": ligand_chain, "author_chain": author, "author_seq_id": number,
                         "component": component, "model": 1}, "atoms": rows, **audit}, posed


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
    require(encoded(doc) == encoded({**expected, "posed_sdf_sha256": sha(raw["posed"])})
            and type(doc["sample_index"]) is int
            and type(doc["instance"]["model"]) is int
            and all(type(row["index"]) is int for row in doc["atoms"]), "NATIVE_CHEM_POSE_MAP_CONFLICT")
    verify_posed_sdf(derived, raw["posed"])
    if expected.get("evidence_version") == 2:
        # Compare what the supplied SDF actually encodes against the independent original graph.
        # Rereading a 3D molblock can itself replace stereo tags based on geometry, so the CIF
        # and its independently reviewed map remain the authority for the predicted pose.
        require(sdf_declarations(raw["posed"]) == expected["sdf_stereo_declarations"], "NATIVE_CHEM_POSED_DECLARATION_CONFLICT")
        imported = _single_sdf(raw["graph"])
        imported.RemoveAllConformers()
        from rdkit import Chem
        imported.AddConformer(Chem.Conformer(_single_sdf(raw["posed"]).GetConformer()))
        _, review = coordinate_stereo(imported)
        require(review["status"] == "MATCH", "NATIVE_CHEM_POSED_STEREO_MISMATCH")
    return {"schema": MAP, "source": expected["source"], "status": "REVIEWED_INPUT_GRAPH_AND_POSE_BINDING",
            **{k:expected[k] for k in ("sample_index", "coordinates_sha256", "input_yaml_sha256",
               "run_id", "attempt_id", "full_inchikey", "instance", "capture_sha256", "graph_sha256")},
            "map_sha256": sha(raw["map"]), "posed_sdf_sha256": sha(raw["posed"]),
            "named_heavy_atoms": len(expected["atoms"]),
            **({"evidence_version":2, "coordinate_stereo_status":expected["stereo_review"]["status"],
                "constraint_coverage":expected["constraint_coverage"]} if expected.get("evidence_version") == 2 else {})}


def export_pose(directory, *, input_path, capture_path, graph_path, cif_path, rank):
    """Write derived files only to a new directory. Preserve all source files byte-for-byte."""
    from pathlib import Path
    paths = [Path(p) for p in (input_path, capture_path, graph_path, cif_path)]
    for path, limit in zip(paths, (1024*1024, 128000, 1000000, 3000000)):
        require(path.is_file() and 0 < path.stat().st_size <= limit, "NATIVE_CHEM_SOURCE_SIZE_OR_RANK")
    input_raw, capture, graph, cif = (p.read_bytes() for p in paths)
    job = strict_json(capture)["job_id"]
    require(paths[3].name == f"{job}_model_{rank}.cif", "NATIVE_CHEM_CIF_FILENAME_MISMATCH")
    directory = Path(directory)
    try:
        doc, posed = pose_material(capture, graph, cif, job=job, rank=rank, input_sha256=sha(input_raw),
                                   **input_ligand(input_raw))
    except StereoReviewError as exc:
        directory.mkdir(exist_ok=False)
        with (directory / "stereo-review.json").open("xb") as out:
            out.write(encoded(exc.report))
        raise
    mapped = encoded({**doc, "posed_sdf_sha256": sha(posed)})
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
