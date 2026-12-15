"""Offline M1 chemistry. The caller owns research authorization, persistence and artifact I/O."""
import base64
import binascii
import hashlib
import io
import json
import re
import sys
from importlib.metadata import version

from rdkit import Chem, rdBase
from rdkit.Chem import rdMolDescriptors

from .rdkit_properties import calculate


METHOD = "M1_TERMINAL_SUBSTITUTION_V1"
TERMINAL_RULES = {
    8: {"ALCOHOL_OH_TO_F":9},
    9: {"TERMINAL_F_TO_CL":17,"TERMINAL_F_TO_BR":35,"TERMINAL_F_TO_OH":8},
    17: {"TERMINAL_CL_TO_F":9,"TERMINAL_CL_TO_BR":35,"TERMINAL_CL_TO_OH":8},
    35: {"TERMINAL_BR_TO_CL":17,"TERMINAL_BR_TO_F":9},
}
MAX_SDF = 1_000_000
MAX_INPUT = 2_000_000
MAX_ATOMS = 2000


def fail(code):
    raise ValueError(code)


def check_representation(mol):
    if mol is None or not 0 < mol.GetNumAtoms() <= MAX_ATOMS:
        fail("INVALID_STRUCTURE_OR_ATOM_LIMIT")
    if (mol.GetStereoGroups() or any(a.HasQuery() or not a.GetAtomicNum() for a in mol.GetAtoms())
            or any(b.HasQuery() for b in mol.GetBonds())):
        fail("STRUCTURE_REPRESENTATION_REQUIRES_REVIEW")
    if any(str(i.specified) != "Specified" for i in Chem.FindPotentialStereo(mol)):
        fail("UNDEFINED_STEREO")
    return mol


def parse_smiles(smiles):
    if not isinstance(smiles, str) or not 0 < len(smiles) <= 10000:
        fail("SMILES_REQUIRED_OR_TOO_LONG")
    params = Chem.SmilesParserParams()
    params.parseName = False
    mol = check_representation(Chem.MolFromSmiles(smiles, params))
    if any(a.GetAtomMapNum() for a in mol.GetAtoms()):
        fail("SOURCE_ATOM_MAP_REQUIRES_REVIEW")
    return mol


def edit_sites(mol):
    sites = []
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum()==6 and atom.GetIsAromatic() and atom.GetDegree()==2 and atom.GetTotalNumHs()==1 and not (atom.GetFormalCharge() or atom.GetIsotope() or atom.GetNumRadicalElectrons()):
            sites.append({"atom_index":atom.GetIdx(),"rule":"AROMATIC_CH_TO_N","element":"C"})
        rules = TERMINAL_RULES.get(atom.GetAtomicNum())
        if not rules or atom.GetDegree() != 1 or atom.GetFormalCharge() or atom.GetIsotope() or atom.GetNumRadicalElectrons():
            continue
        bond = atom.GetBonds()[0]
        neighbor = atom.GetNeighbors()[0]
        if atom.GetAtomicNum() == 8 and (atom.GetTotalNumHs() != 1 or neighbor.GetHybridization() != Chem.HybridizationType.SP3):
            continue
        if bond.GetBondType() == Chem.BondType.SINGLE and neighbor.GetAtomicNum() == 6:
            sites.extend({"atom_index":atom.GetIdx(),"rule":rule,"element":atom.GetSymbol()} for rule in rules)
    return sites


def profile(smiles, mol=None):
    mol = parse_smiles(smiles) if mol is None else mol
    result = calculate({"id": "molecule", "smiles": smiles})
    result["descriptors"]["Formula"] = rdMolDescriptors.CalcMolFormula(mol)
    return {k: result[k] for k in ("identity", "descriptors", "svg")} | {"edit_sites": edit_sites(mol)}


def record_error(exc):
    code = str(exc)
    return code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", code) else "CHEMICAL_PROCESSING_FAILED"


def profiles(values):
    if not isinstance(values, list) or len(values) > 1000 or any(not isinstance(s, str) for s in values):
        fail("INVALID_SMILES_BATCH")
    result = {}
    for smiles in dict.fromkeys(values):
        try:
            result[smiles] = profile(smiles)
        except (ValueError, RuntimeError, OverflowError) as exc:
            result[smiles] = {"error": record_error(exc)}
    return result


def plain_molecule(mol):
    """Remove input atom maps on a copy, preserving stereo and submitted coordinates."""
    plain = Chem.Mol(mol)
    for atom in plain.GetAtoms():
        atom.SetAtomMapNum(0)
    return plain


def sdf_record(block, ordinal):
    fallback = f"SDF-{ordinal:04d}"
    row = {"mol_id": fallback, "smiles": None}
    try:
        mol = next(iter(Chem.ForwardSDMolSupplier(io.BytesIO(block), sanitize=True, removeHs=False, strictParsing=True)), None)
        if mol is None:
            fail("INVALID_SDF_RECORD")
        key = next((p for p in mol.GetPropNames() if p.casefold() in ("mol_id", "mol id")), None)
        name = (mol.GetProp(key) if key else (mol.GetProp("_Name") if mol.HasProp("_Name") else "")).strip()
        if len(name) > 160 or any(ord(c) < 32 for c in name):
            fail("INVALID_MOLECULE_ID")
        row["mol_id"] = name or fallback
        check_representation(mol)
        plain = plain_molecule(mol)
        smiles = Chem.MolToSmiles(Chem.RemoveHs(plain), isomericSmiles=True)
        recovered = parse_smiles(smiles)
        original_key = Chem.MolToInchiKey(plain)
        if (not original_key or Chem.MolToInchiKey(recovered) != original_key
                or Chem.MolToSmiles(recovered, isomericSmiles=True) != smiles):
            fail("SDF_IDENTITY_ROUNDTRIP_FAILED")
        row.update(smiles=smiles, full_inchikey=original_key)
    except (ValueError, RuntimeError, UnicodeError, OverflowError) as exc:
        row["error"] = record_error(exc)
    return row


def sdf(encoded):
    if not isinstance(encoded, str) or len(encoded) > (MAX_SDF + 2) // 3 * 4:
        fail("SDF_SIZE_LIMIT")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        fail("INVALID_SDF_ENCODING")
    if not 0 < len(raw) <= MAX_SDF:
        fail("SDF_SIZE_LIMIT")
    rows, lines = [], []
    for line in raw.splitlines(keepends=True):
        lines.append(line)
        if line.rstrip(b"\r\n") == b"$$$$":
            if len(rows) >= 500:
                fail("SDF_RECORD_LIMIT")
            rows.append(sdf_record(b"".join(lines), len(rows) + 1))
            lines = []
    if not rows or b"".join(lines).strip():
        fail("SDF_RECORD_BOUNDARIES_INVALID")
    return {"rows": rows, "source_sha256": hashlib.sha256(raw).hexdigest()}


def stereo_topology(mol):
    # Atom order and bond order are retained by element replacement. Compare local
    # parity and stereo-defining neighbour indices, independent of CIP priorities.
    return {
        "atoms": [(a.GetIdx(), str(a.GetChiralTag()), [n.GetIdx() for n in a.GetNeighbors()])
                  for a in mol.GetAtoms() if a.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED],
        "bonds": [(b.GetIdx(), str(b.GetStereo()), list(b.GetStereoAtoms()))
                  for b in mol.GetBonds() if b.GetStereo() != Chem.BondStereo.STEREONONE],
    }


def edit(req):
    smiles, origin, site, rule = (req.get(k) for k in ("smiles", "origin", "atom_index", "rule"))
    if origin not in ("MANUAL", "RULE") or type(site) is not int or not isinstance(rule, str):
        fail("INVALID_EDIT_REQUEST")
    mol = parse_smiles(smiles)
    if len(Chem.GetMolFrags(mol)) != 1:
        fail("EDIT_REQUIRES_SINGLE_COMPONENT")
    if not any(s["rule"] == rule and s["atom_index"] == site for s in edit_sites(mol)):
        fail("RULE_OR_SITE_NOT_APPLICABLE")
    product = Chem.RWMol(mol)
    atom = product.GetAtomWithIdx(site)
    before = atom.GetAtomicNum()
    after = 7 if rule == "AROMATIC_CH_TO_N" else TERMINAL_RULES[before][rule]
    atom.SetAtomicNum(after)
    atom.SetNumExplicitHs(0)
    Chem.SanitizeMol(product)
    Chem.AssignStereochemistry(product, cleanIt=True, force=True)
    check_representation(product)
    if stereo_topology(mol) != stereo_topology(product):
        fail("STEREOCHEMISTRY_CHANGED")
    child_smiles = Chem.MolToSmiles(product, canonical=True, isomericSmiles=True)
    # RDKit records the permutation used for this exact canonical serialization.
    output_order = json.loads(product.GetProp("_smilesAtomOutputOrder"))
    permutation = {old: new for new, old in enumerate(output_order)}
    parsed = parse_smiles(child_smiles)
    if set(permutation) != set(range(mol.GetNumAtoms())) or parsed.GetNumAtoms() != mol.GetNumAtoms():
        fail("ATOM_MAPPING_FAILED")
    for a in mol.GetAtoms():
        i = a.GetIdx()
        b = parsed.GetAtomWithIdx(permutation[i])
        neighbors = {permutation[n.GetIdx()] for n in a.GetNeighbors()}
        if (b.GetAtomicNum() != (after if i == site else a.GetAtomicNum())
                or a.GetFormalCharge() != b.GetFormalCharge() or a.GetIsotope() != b.GetIsotope()
                or neighbors != {n.GetIdx() for n in b.GetNeighbors()}):
            fail("ATOM_MAPPING_FAILED")
    parent, child = profile(smiles, mol), profile(child_smiles, parsed)
    from .byok_qualification import depiction
    for structure, index, side in ((mol, site, parent), (parsed, permutation[site], child)):
        edges = [(index, n.GetIdx()) for n in structure.GetAtomWithIdx(index).GetNeighbors()]
        side["highlighted_svg"] = depiction(structure, [index], edges)
    parent_hash, child_hash = (p["identity"]["identity_hash"] for p in (parent, child))
    if parent_hash == child_hash:
        fail("EDIT_PRODUCED_NO_CHANGE")
    return {"status": "PASS", "method": METHOD, "origin": origin, "rule": rule, "atom_index": site,
            "parent": parent, "child": child, "parent_identity_hash": parent_hash, "child_identity_hash": child_hash,
            "atom_mapping": [{"parent_index": i, "child_index": permutation[i]} for i in range(mol.GetNumAtoms())],
            "element_change": {"before_atomic_number": before, "after_atomic_number": after},
            "stereo": {"status": "PRESERVED", "criterion": "LOCAL_PARITY_AND_BOND_STEREO", "altered_stereo": []},
            "provenance": "REAL_COMPUTED", "new_affinity_prediction": False, "experimental_activity": "NOT_AVAILABLE"}


def campaign_quality(req):
    """Independent ETKDG geometry triage, not a source of assigned stereochemistry."""
    from rdkit.Chem import AllChem, QED, FilterCatalog
    from rdkit.Contrib.SA_Score import sascorer
    params = FilterCatalog.FilterCatalogParams()
    params.AddCatalog(FilterCatalog.FilterCatalogParams.FilterCatalogs.PAINS)
    alerts = FilterCatalog.FilterCatalog(params)
    out = {}
    for key, smiles in req["items"].items():
        try:
            mol = Chem.MolFromSmiles(smiles)
            if (not mol or Chem.MolToInchiKey(mol) != key or len(Chem.GetMolFrags(mol)) != 1
                    or any(str(i.specified) == "Unspecified" for i in Chem.FindPotentialStereo(mol))):
                out[key] = {"status":"IDENTITY_OR_UNASSIGNED_STEREO"}
                continue
            settings = AllChem.ETKDGv3()
            settings.randomSeed = 17
            settings.numThreads = 1
            probe = Chem.AddHs(mol)
            if AllChem.EmbedMolecule(probe,settings) < 0:
                out[key] = {"status":"EMBEDDING_FAILED"}
                continue
            Chem.AssignStereochemistryFrom3D(probe)
            if Chem.MolToInchiKey(Chem.RemoveHs(probe)) != key:
                out[key] = {"status":"STEREO_DRIFT"}
                continue
            out[key] = dict(status="PASS", qed=QED.qed(mol), sa=sascorer.calculateScore(mol),
                            pains=alerts.HasMatch(mol), sdf=Chem.MolToMolBlock(probe)+"$$$$\n")
        except (RuntimeError, ValueError):
            out[key] = {"status":"QC_FAILED"}
    return {"results":out}


def dispatch(req):
    installed = version("rdkit")
    if installed not in {"2026.3.4", "2026.03.4"}:
        fail("RDKIT_ENVIRONMENT_VERSION_DRIFT")
    if not isinstance(req, dict):
        fail("INVALID_CHEMISTRY_REQUEST")
    op = req.get("op")
    if op == "preflight_d2":
        from .m3_d2_runtime import normalize_stereo
        from rdkit.Chem.MolStandardize import rdMolStandardize
        for expected,smiles in req["items"].items():
            mol = normalize_stereo(parse_smiles(smiles))
            cleaned = rdMolStandardize.Cleanup(mol)
            if (Chem.MolToInchiKey(mol) != expected or Chem.MolToSmiles(cleaned) !=
                    Chem.MolToSmiles(rdMolStandardize.Cleanup(cleaned))):
                fail("D2_NORMALIZATION_UNSTABLE")
        out = {"status":"PASS","checked":len(req["items"])}
    elif op == "campaign_quality":
        out = campaign_quality(req)
    elif op == "profiles":
        out = {"profiles": profiles(req.get("smiles"))}
    elif op == "sdf":
        out = sdf(req.get("content_base64"))
    elif op == "mapped_comparison":
        from .derivative_comparison import compare
        out = compare(req)
    elif op in ("byok_parent", "byok_edit"):
        from . import byok_chemistry
        out = byok_chemistry.parent(req) if op == "byok_parent" else byok_chemistry.edit(req)
    elif op == "edit":
        out = edit(req)
    else:
        fail("UNSUPPORTED_CHEMISTRY_OPERATION")
    return {**out, "version": installed}


def main():
    data = sys.stdin.buffer.read(MAX_INPUT + 1)
    try:
        if len(data) > MAX_INPUT:
            fail("CHEMISTRY_INPUT_LIMIT")
        with rdBase.BlockLogs():
            out = dispatch(json.loads(data))
    except (ValueError, RuntimeError, OverflowError) as exc:
        print(json.dumps({"error": record_error(exc)}))
        return 2
    print(json.dumps(out, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
