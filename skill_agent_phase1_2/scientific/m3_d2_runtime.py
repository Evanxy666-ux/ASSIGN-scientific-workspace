"""Self-contained cloud adapter for the reviewed ASSIGN overlay. No model imports at module load."""
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile


def require(ok, code):
    if not ok:
        raise ValueError("M3_D2_" + code)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ensure_weight_descriptor():
    """Resolve the legacy Boltz 2.2.1 lookup in this isolated child only."""
    from rdkit import Chem
    from rdkit.Chem import AllChem, Descriptors

    if not hasattr(AllChem, "Descriptors"):
        AllChem.Descriptors = Descriptors
    weight = getattr(AllChem.Descriptors, "MolWt", None)
    require(callable(weight) and weight is Descriptors.MolWt and
            46.06 < weight(Chem.MolFromSmiles("CCO")) < 46.08, "DESCRIPTOR_MISMATCH")


def materialize(source, dest, pins):
    require(source.is_absolute() and source.resolve() == source, "OVERLAY_PATH_INVALID")
    require(importlib.metadata.version("boltz") == "2.2.1", "VERSION_DRIFT")
    package = Path(importlib.util.find_spec("boltz").origin).parent
    for name, digest in pins["sources"].items():
        require(sha(package / name) == digest, "SOURCE_DRIFT")
    overlay = dest / "02_protocol_d_overlay"
    for name, (size, digest) in pins["files"].items():
        path = source / name
        require(path.resolve() == path and path.is_file() and path.stat().st_size == size, "ORIGINAL_MISSING")
        data = path.read_bytes()
        require(b"\r" not in data and hashlib.sha256(data).hexdigest() == digest, "ORIGINAL_DRIFT")
        folder = overlay if name.endswith(".py") else dest / "01_source_baseline"
        folder.mkdir(exist_ok=True)
        with (folder / name).open("xb") as out:
            out.write(data)
    require(len(list(overlay.glob("*.py"))) == 9, "INCOMPLETE")
    baseline = json.loads((dest / "01_source_baseline/EXPECTED_PRODUCTION_ASSETS.json").read_bytes())
    # Mirror the hook's absolute-path and byte gates before reporting readiness.
    for relative in ("data/feature/featurizerv2.py", "data/module/inferencev2.py"):
        path = package / relative
        matches = [a["sha256"] for a in baseline["assets"] if a["path"] == str(path)]
        require(matches == [sha(path)], "HOOK_SOURCE_DRIFT")
    ensure_weight_descriptor()
    # Import only the clean copy, never arbitrary sibling modules on the host.
    sys.path.insert(0, str(overlay))
    import featurizer_d2_hook as hook
    import affinity_atom_remap as remap
    require(hook.apply_to_boltz is remap.apply_to_boltz and callable(hook.install_hooks)
            and len(remap.ARITIES) == 7, "HOOK_TEST_FAILED")


def attest(folder, pins):
    with tempfile.TemporaryDirectory() as tmp:
        materialize(Path(folder), Path(tmp), pins)
    return {"status": "D2_READY", "verified_files": 9, "source_sha256": pins["sources"],
            "asset_sha256": {name: entry[1] for name, entry in pins["files"].items()}}


def normalize_stereo(molecule):
    from rdkit import Chem
    mol = Chem.Mol(molecule)
    for atom in mol.GetAtoms():
        if atom.GetSymbol() == "N" and atom.GetFormalCharge() == 1 and atom.GetTotalNumHs():
            atom.SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
        if atom.GetSymbol() == "P":
            terminal = [a for a in atom.GetNeighbors() if a.GetDegree() == 1 and a.GetSymbol() in ("O", "S")]
            if (any(mol.GetBondBetweenAtoms(atom.GetIdx(), a.GetIdx()).GetBondTypeAsDouble() == 2 for a in terminal)
                    and any(a.GetTotalNumHs() or a.GetFormalCharge() == -1 for a in terminal)):
                atom.SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    require(Chem.MolToInchiKey(mol) == Chem.MolToInchiKey(molecule), "STEREO_IDENTITY_CHANGED")
    return mol


def preflight(smiles, expected):
    from rdkit import Chem
    from boltz.data.parse.schema import standardize
    mol = normalize_stereo(Chem.MolFromSmiles(smiles))
    require(Chem.MolToInchiKey(mol) == expected, "IDENTITY_MISMATCH")
    def canonical(m):
        return Chem.MolToSmiles(Chem.RemoveHs(m))
    first = Chem.MolFromSmiles(standardize(canonical(mol)))
    again = Chem.MolFromSmiles(standardize(canonical(first)))
    require(canonical(first) == canonical(again) and Chem.MolToInchiKey(first) == expected,
            "STANDARDIZATION_DRIFT")
    return Chem.RemoveHs(first)


def stereo_qc(output, expected, named):
    """Read the actual predicted ligand coordinates using the parser's atom names."""
    import gemmi
    from rdkit import Chem
    files = list(output.rglob("*_model_0.cif"))
    require(len(files) == 1, "POSE_COUNT")
    block = gemmi.cif.read_file(str(files[0])).sole_block()
    table = block.find("_atom_site.", ["label_asym_id", "label_atom_id", "type_symbol",
                                      "Cartn_x", "Cartn_y", "Cartn_z"])
    xyz = {}
    for chain, name, element, x, y, z in table:
        if chain == "B" and element.upper() not in {"H", "D"}:
            require(name not in xyz, "DUPLICATE_ATOM")
            xyz[name] = (element.upper(), (float(x), float(y), float(z)))
    ref = Chem.RemoveHs(named)
    require(Chem.MolToSmiles(ref) == Chem.MolToSmiles(expected) and len(xyz) == ref.GetNumAtoms(),
            "OUTPUT_GRAPH_MISMATCH")
    conformer = Chem.Conformer(len(xyz))
    conformer.Set3D(True)
    for atom in ref.GetAtoms():
        element, coords = xyz.pop(atom.GetProp("name"))
        require(element == atom.GetSymbol().upper(), "ELEMENT_MISMATCH")
        conformer.SetAtomPosition(atom.GetIdx(), coords)
    observed = Chem.Mol(ref)
    observed.RemoveAllConformers()
    observed.AddConformer(conformer)
    Chem.RemoveStereochemistry(observed)
    Chem.AssignStereochemistryFrom3D(observed)
    defined = [a.GetIdx() for a in ref.GetAtoms() if a.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED]
    failed = [i for i in defined if ref.GetAtomWithIdx(i).GetChiralTag() != observed.GetAtomWithIdx(i).GetChiralTag()]
    bonds = [b.GetIdx() for b in ref.GetBonds() if b.GetStereo() in (Chem.BondStereo.STEREOE, Chem.BondStereo.STEREOZ)]
    changed = [i for i in bonds if ref.GetBondWithIdx(i).GetStereo() != observed.GetBondWithIdx(i).GetStereo()]
    return dict(status="FAIL" if failed or changed else "PASS", defined_atoms=len(defined),
                defined_bonds=len(bonds), changed_atoms=failed, changed_bonds=changed, pose_sha256=sha(files[0]))


def predict(job, request, pins, cli):
    # Use a new directory on each GPU attempt. No processed data can survive a retry.
    root = job / ("execution-" + os.environ["CUDA_VISIBLE_DEVICES"])
    root.mkdir()
    materialize(Path(request["overlay"]), root, pins)
    import launch_protocol_d2 as launcher
    import d2_evidence as ev
    from rdkit import Chem
    from rdkit.Chem import rdDepictor
    from boltz.data.parse.csv import parse_csv
    manifest = json.loads((job / "manifest.json").read_bytes())
    ligand = manifest["molecule"]
    mol = preflight(ligand["smiles"], ligand["full_inchikey"])
    rdDepictor.Compute2DCoords(mol)
    sdf = root / "identity.sdf"
    sdf.write_text(Chem.MolToMolBlock(mol) + "$$$$\n", encoding="utf8", newline="\n")
    require(Chem.MolToInchiKey(Chem.SDMolSupplier(str(sdf))[0]) == ligand["full_inchikey"], "SDF_DRIFT")
    doc = json.loads((job / "input.yaml").read_bytes())
    protein = doc["sequences"][0]["protein"]
    seq = protein["sequence"]
    msa = root / "04_inputs/frozen_msa/window.csv"
    msa.parent.mkdir(parents=True)
    shutil.copyfile(job / protein["msa"], msa)
    require(sha(msa) == request["frozen_msa_sha256"] and b"\r" not in msa.read_bytes(), "MSA_DRIFT")
    protein["msa"] = msa.relative_to(root).as_posix()
    doc["sequences"][1]["ligand"]["smiles"] = Chem.MolToSmiles(mol)
    source = root / "input.yaml"
    source.write_text(json.dumps(doc), encoding="utf8")
    ref = root / "reference.npz"
    parse_csv(msa, max_seqs=8192).dump(ref)
    row = dict(job_id=job.name, input_record_id="input", compound=str(ligand["id"]), seed=request["seed"],
               input_yaml="input.yaml", input_yaml_hash=sha(source), sdf_hash=sha(sdf),
               raw_msa_relative_path=protein["msa"], raw_msa_sha256=sha(msa), raw_msa_source_B_sha256=sha(msa),
               msa_binding_status="FROZEN_EXPLICIT", msa_remote_generation_allowed="NO",
               protein_length=len(seq), protein_sequence_sha256=manifest["construct"]["sequence_sha256"],
               processed_msa_reference_path=ref.name, processed_msa_reference_sha256=sha(ref),
               output_dir="results", frozen_isomeric_smiles=Chem.MolToSmiles(mol),
               provenance_dir="results/evidence", trace_dir="11_future_trace/"+job.name+"/attempt_0001",
               affinity_relative_path="boltz_results_input/predictions/input/affinity_input.json",
               **{k: pins["files"][name][1] for k, name in launcher.CORE.items()})
    import csv
    validation = root / ev.MANIFEST
    validation.parent.mkdir()
    with validation.open("x", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(row), lineterminator="\n")
        writer.writeheader()
        writer.writerow(row)
    os.chdir(root)
    ctx = dict(job_id=job.name, d2_binding=ev.binding(root, row), cli={"argv": cli})
    main, ctx = launcher.bind_execution(root, row, ctx)
    def offline(cache):
        require(all((Path(cache) / f).is_file() for f in ("boltz2_aff.ckpt","boltz2_conf.ckpt"))
                and (Path(cache) / "mols").is_dir(), "OFFLINE_CACHE_REQUIRED")
    main.download_boltz2 = offline
    named = []
    original = main.parse_yaml
    def capture(*args, **kwargs):
        target = original(*args, **kwargs)
        named.extend(m for m in target.extra_mols.values()
                     if Chem.MolToSmiles(Chem.RemoveHs(m)) == Chem.MolToSmiles(mol))
        return target
    main.parse_yaml = capture
    os.environ.update(BOLTZ_AFFINITY_TRACE="1", BOLTZ_AFFINITY_TRACE_JOB_ID=job.name,
                      BOLTZ_AFFINITY_TRACE_ROOT=str(root / row["trace_dir"]),
                      BOLTZ_AFFINITY_TRACE_CONTEXT=json.dumps(ctx, sort_keys=True))
    main.cli.main(args=cli, standalone_mode=False)
    receipt = ev.bind_completed_job(root, row)
    require(len(named) == 1 and receipt["status"] == "BOUND_PENDING_SCIENTIFIC_QC", "INCOMPLETE_EVIDENCE")
    qc = stereo_qc(root / "results", mol, named[0])
    qc.update(job_id=job.name, seed=request["seed"], msa_sha256=sha(msa), identity=ligand["full_inchikey"],
              asset_sha256={k:v[1] for k,v in pins["files"].items()}, input_sha256=sha(job / "input.yaml"))
    ev.exclusive_json(root / "results/evidence/stereo_qc.json", qc)
    for path in (source, sdf, validation, root / row["trace_dir"] / "affinity_trace_manifest.json"):
        shutil.copyfile(path, root / "results/evidence" / path.name)
    (root / "results").rename(job / "results")
