"""Offline CPU contacts for one supplied pose. The web process needs only the stdlib."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

METHOD = "assign.cpu-plip.contacts.v1"
SCOPE = "LOCAL_CPU_SELECTED_RECEPTOR_LIGAND"
FILES = {"xml": "report.xml", "receipt": "plip-evidence.json"}
INTERACTIONS = {"hydrophobic_interaction", "hydrogen_bond", "water_bridge", "salt_bridge",
                "pi_stack", "pi_cation_interaction", "halogen_bond", "metal_complex"}
AA = dict(zip("ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL".split(),
              "ARNDCQEGHILKMFPSTWYV"))


# Complete ordinary protein heavy atoms in the PDB naming convention.
SIDE_CHAIN_ATOMS = {
    "ALA": "CB", "ARG": "CB CG CD NE CZ NH1 NH2", "ASN": "CB CG OD1 ND2",
    "ASP": "CB CG OD1 OD2", "CYS": "CB SG", "GLN": "CB CG CD OE1 NE2",
    "GLU": "CB CG CD OE1 OE2", "GLY": "", "HIS": "CB CG ND1 CD2 CE1 NE2",
    "ILE": "CB CG1 CG2 CD1", "LEU": "CB CG CD1 CD2", "LYS": "CB CG CD CE NZ",
    "MET": "CB CG SD CE", "PHE": "CB CG CD1 CD2 CE1 CE2 CZ", "PRO": "CB CG CD",
    "SER": "CB OG", "THR": "CB OG1 CG2", "TRP": "CB CG CD1 CD2 NE1 CE2 CE3 CZ2 CZ3 CH2",
    "TYR": "CB CG CD1 CD2 CE1 CE2 CZ OH", "VAL": "CB CG1 CG2",
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sha(path):
    return digest(path.read_bytes())


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def _arguments(directory):
    script = Path(__file__).resolve()
    native = os.environ.get("ASSIGN_PLIP_PYTHON")
    if native:
        executable = Path(native)
        check(executable.is_absolute() and executable.is_file(), "PLIP_RUNTIME_NOT_CONFIGURED")
        return [str(executable), "-I", "-B", str(script), str(directory)]
    distro = os.environ.get("ASSIGN_PLIP_WSL_DISTRO", "")
    interpreter = os.environ.get("ASSIGN_PLIP_WSL_PYTHON", "")
    check(os.name == "nt" and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", distro)
          and re.fullmatch(r"/(?:[A-Za-z0-9_.+-]+/)*python(?:[0-9.]+)?", interpreter)
          and ".." not in interpreter.split("/"), "PLIP_RUNTIME_NOT_CONFIGURED")
    def mounted(p):
        check(re.fullmatch("[A-Za-z]:", p.drive), "PLIP_REQUIRES_LOCAL_FILES")
        return "/mnt/" + p.drive[0].lower() + p.as_posix()[2:]
    wsl = Path(os.environ["SystemRoot"]) / "System32" / "wsl.exe"
    return [str(wsl), "-d", distro, "--cd", "/", "--exec", "/usr/bin/timeout", "-k", "5", "105",
            interpreter, "-I", "-B", mounted(script), mounted(directory)]


def analyze(payload, directory):
    """Execute a configured scientific interpreter in a new operator-owned work directory."""
    directory = Path(directory)
    check(directory.is_absolute() and directory.resolve() == directory and directory.is_dir()
          and not any(directory.iterdir()), "PLIP_FRESH_DIRECTORY_REQUIRED")
    args = _arguments(directory)
    raw = json.dumps(payload, ensure_ascii=False).encode()
    check(len(raw) <= 5_000_000, "PLIP_INPUT_TOO_LARGE")
    (directory / "input.json").write_bytes(raw)
    try:
        run = subprocess.run(args, capture_output=True, timeout=115, cwd=directory.parent, check=False,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("PLIP_RUNTIME_FAILED_OR_TIMED_OUT") from None
    if run.returncode:
        codes = re.findall(rb"PLIP_ERROR ([A-Z][A-Z0-9_]{2,90})", run.stdout[-2048:])
        raise ValueError(codes[-1].decode() if codes else "PLIP_RUNTIME_FAILED") from None
    record = directory / FILES["receipt"]
    check(record.is_file() and record.stat().st_size < 8_000_000, "PLIP_EVIDENCE_MISSING")
    result = json.loads(record.read_bytes())
    check(result["request_sha256"] == digest(raw) and result["xml_sha256"] == sha(directory / FILES["xml"]),
          "PLIP_EVIDENCE_BINDING_FAILED")
    result["files"] = {k: {"filename": v, "sha256": sha(directory / v)} for k,v in FILES.items()}
    return result


def _parse_structure(payload):
    import gemmi
    fmt = payload.get("structure_format")
    text = payload["structure_text"]
    check(isinstance(text, str) and 0 < len(text) <= 3_000_000, "PLIP_STRUCTURE_SIZE")
    if fmt == "pdb":
        structure = gemmi.read_pdb_string(text)
    elif fmt == "mmcif":
        structure = gemmi.make_structure_from_block(gemmi.cif.read_string(text).sole_block())
    else:
        raise ValueError("PLIP_STRUCTURE_FORMAT")
    check(len(structure) == 1, "PLIP_EXACTLY_ONE_MODEL_REQUIRED")
    model = structure[0]
    # mmCIF may store a ligand in a separate label_asym_id with the same author chain.
    same_author = [c for c in model if c.name == payload["protein_chain"]]
    protein = [c for c in same_author if any(r.het_flag == "A" for r in c)]
    check(len(protein) == 1, "PLIP_RECEPTOR_CHAIN_AMBIGUOUS")
    residues = [r for r in protein[0] if r.het_flag == "A"]
    check(0 < len(residues) <= 5000, "PLIP_POLYMER_CHAIN_REQUIRED")
    # Fail closed if a modified amino acid would have been dropped.
    check(not any(r.het_flag != "A" and gemmi.find_tabulated_residue(r.name).is_amino_acid() for c in same_author for r in c),
          "PLIP_MODIFIED_POLYMER_UNSUPPORTED")
    selected = [r for c in model if c.name == payload["ligand_chain"] for r in c
                if r.het_flag != "A" and r.name == payload["ligand_resname"]
                and r.seqid.num == payload["ligand_resseq"] and not r.seqid.icode.strip()]
    check(len(selected) == 1, "PLIP_EXACTLY_ONE_LIGAND_REQUIRED")
    ligand = selected[0]
    # A covalently bound ligand cannot be reinterpreted as an isolated graph.
    def refers_to_ligand(address):
        return (address.chain_name == payload["ligand_chain"] and address.res_id.name == ligand.name
                and address.res_id.seqid == ligand.seqid)
    for connection in structure.connections:
        if str(connection.type).split(".")[-1] in {"Covale", "Disulf", "MetalC"}:
            check(refers_to_ligand(connection.partner1) == refers_to_ligand(connection.partner2),
                  "PLIP_BOUND_COFACTOR_OR_COVALENT_LIGAND_UNSUPPORTED")
    ligand_serials = {a.serial for a in ligand}
    for source, bonded in structure.conect_map.items():
        check(all((source in ligand_serials) == (partner in ligand_serials) for partner in bonded),
              "PLIP_INTERRESIDUE_LIGAND_BOND_UNSUPPORTED")
    check(all(math.isfinite(a.occ) and 0.99 <= a.occ <= 1.01 for r in residues+[ligand] for a in r),
          "PLIP_PARTIAL_OR_INVALID_OCCUPANCY")
    check(not any(a.altloc not in ("", " ", "\x00") for r in residues+[selected[0]] for a in r),
          "PLIP_ALTERNATE_POSE_REQUIRES_SELECTION")
    return residues, selected[0]


def _ligand_mapping(payload, ligand):
    from rdkit import Chem
    text = payload["ligand_sdf"]
    blocks = text.split("$$$$")
    check(len(text) <= 1_000_000 and len(blocks) == 2 and not blocks[1].strip(),
          "PLIP_SINGLE_SDF_REQUIRED")
    mol = Chem.MolFromMolBlock(blocks[0], sanitize=True, removeHs=False, strictParsing=True)
    expected = Chem.MolFromSmiles(payload["ligand_smiles"])
    check(mol is not None and expected is not None, "PLIP_INVALID_LIGAND")
    check(mol.GetNumConformers() == 1 and mol.GetConformer().Is3D(), "PLIP_ALIGNED_3D_SDF_REQUIRED")
    check(Chem.MolToSmiles(Chem.RemoveHs(mol)) == Chem.MolToSmiles(expected)
          and not any(str(s.specified) != "Specified" for s in Chem.FindPotentialStereo(expected)),
          "PLIP_LIGAND_STEREO_OR_IDENTITY")
    atoms = [a for a in ligand if not a.element.is_hydrogen]
    heavy = [a for a in mol.GetAtoms() if a.GetAtomicNum() != 1]
    check(0 < len(atoms) == len(heavy) <= 500 and len({a.name for a in atoms}) == len(atoms),
          "PLIP_HEAVY_ATOM_COUNT_OR_NAMES")
    conf = mol.GetConformer()
    ordered, mapping = [], []
    for atom in heavy:
        v = conf.GetAtomPosition(atom.GetIdx())
        matches = [a for a in atoms if a.element.atomic_number == atom.GetAtomicNum()
                   and math.dist((v.x,v.y,v.z),(a.pos.x,a.pos.y,a.pos.z)) <= 0.02]
        check(len(matches) == 1 and matches[0].name not in {a.name for a in ordered},
              "PLIP_COORDINATE_MAPPING_AMBIGUOUS")
        a = matches[0]
        conf.SetAtomPosition(atom.GetIdx(), (a.pos.x,a.pos.y,a.pos.z))
        ordered.append(a)
        mapping.append({"sdf_atom_index": atom.GetIdx()+1, "source_atom_name": a.name, "element": a.element.name,
                        "sdf_pose_distance_angstrom": round(math.dist((v.x,v.y,v.z),(a.pos.x,a.pos.y,a.pos.z)), 6),
                        "export_name": f"X{len(ordered):03d}"})
    Chem.AssignStereochemistryFrom3D(mol, conf.GetId(), replaceExistingTags=True)
    check(Chem.MolToSmiles(Chem.RemoveHs(mol)) == Chem.MolToSmiles(expected),
          "PLIP_POSE_STEREOCHEMISTRY_MISMATCH")
    return ordered, mapping


def _pose(payload, directory):
    residues, ligand = _parse_structure(payload)
    lig_atoms, am = _ligand_mapping(payload, ligand)
    seq, start = payload["canonical_sequence"], payload["canonical_start"]
    check(isinstance(seq, str) and re.fullmatch(r"[ACDEFGHIKLMNPQRSTVWY]{1,10000}", seq)
          and type(start) is int and start >= 1, "PLIP_CANONICAL_SEQUENCE_REQUIRED")
    rows, mapping = [], []
    def line(atom,record,name,res,chain,pos):
        i = len(rows)+1
        xyz=(atom.pos.x,atom.pos.y,atom.pos.z)
        check(i<100000 and len(name)<=4 and all(math.isfinite(x) and -999.999 <= x <= 9999.999 for x in xyz),
              "PLIP_PDB_REPRESENTATION_LIMIT")
        rows.append(f"{record:6s}{i:5d} {name:>4s} {res:3s} {chain}{pos:4d}    "
                    f"{xyz[0]:8.3f}{xyz[1]:8.3f}{xyz[2]:8.3f}{1.:6.2f}{0.:6.2f}          {atom.element.name:>2s}\n")
    previous = None
    seen = set()
    source_mapping=payload.get("reviewed_mapping")
    reviewed=None
    if source_mapping is not None:
        check(0<len(source_mapping)<=5000 and all(s["chain"]==payload["protein_chain"] for s in source_mapping),"PLIP_CANONICAL_MAPPING_DRIFT")
        valid=[s for s in source_mapping if s["auth_seq_id"] is not None and not s.get("excluded_reason")]
        reviewed={(s["auth_seq_id"],s["insertion_code"]):s for s in valid}
        check(len(reviewed)==len(valid) and len({s["canonical_position"] for s in valid})==len(valid),"PLIP_CANONICAL_MAPPING_DRIFT")
    for i,res in enumerate(residues,1):
        key=(res.seqid.num,res.seqid.icode.strip())
        if reviewed is not None and key not in reviewed:
            previous=None
            continue
        pos=reviewed[key]["canonical_position"] if reviewed is not None else start+i-1
        aa = AA.get(res.name)
        check(aa is not None and 1<=pos<=len(seq) and aa==seq[pos-1] and (reviewed is None or reviewed[key]["aa"]==aa),"PLIP_CANONICAL_SEQUENCE_MISMATCH")
        check(key not in seen, "PLIP_RESIDUE_ID_AMBIGUOUS")
        seen.add(key)
        heavy=[a for a in res if not a.element.is_hydrogen]; names={a.name:a for a in heavy}
        backbone = {"N", "CA", "C", "O"}
        check(len(names) == len(heavy) and backbone <= names.keys(), "PLIP_INCOMPLETE_BACKBONE")
        required = backbone | set(SIDE_CHAIN_ATOMS[res.name].split())
        optional = {"OXT"} if i == len(residues) else set()
        check(required <= names.keys() <= required | optional, "PLIP_INCOMPLETE_OR_NONSTANDARD_RESIDUE")
        check(all(atom.element.name == name[0] for name, atom in names.items()),
              "PLIP_PROTEIN_ELEMENT_MISMATCH")
        if previous is not None:
            if reviewed is not None and mapping and pos!=mapping[-1]["canonical_position"]+1:
                rows.append("TER\n")
            else:
                check(1.0 <= previous.dist(names["N"].pos) <= 1.9,"PLIP_DISCONTIGUOUS_RECEPTOR")
        previous=names["C"].pos
        mapping.append({"canonical_position":pos,"aa":aa,"chain":payload["protein_chain"],
                        "auth_seq_id":key[0],"insertion_code":key[1],"export_resseq":i})
        for a in heavy: line(a,"ATOM",a.name,res.name,"A",i)
    if reviewed is not None:
        check(bool(mapping) and set(reviewed)==seen,"PLIP_CANONICAL_MAPPING_DRIFT")
    rows.append("TER\n")
    for a,m in zip(lig_atoms,am):line(a,"HETATM",m["export_name"],"LIG","B",1)
    rows.append("END\n")
    (directory/"bound.pdb").write_text("".join(rows),encoding="ascii")
    (directory/"ligand.sdf").write_bytes(payload["ligand_sdf"].encode())
    return am,mapping


def parse_xml(raw, mapping):
    """Parse an XML from the normalized A/B export. Parsing alone proves no execution."""
    check(isinstance(raw,bytes) and b"\x00" not in raw,"PLIP_XML_REJECTED")
    check(len(raw)<=8_000_000 and b"<!DOCTYPE" not in raw.upper() and b"<!ENTITY" not in raw.upper(),
          "PLIP_XML_REJECTED")
    sites=[s for s in ET.fromstring(raw).findall(".//bindingsite")
           if [s.findtext("identifiers/"+x) for x in ("hetid","chain","position")]==["LIG","B","1"]]
    check(len(sites)==1,"PLIP_XML_SITE_MISMATCH")
    lookup={m["export_resseq"]:m for m in mapping}
    found=[]
    for interaction in sites[0].findall("interactions/*/*"):
        check(interaction.tag in INTERACTIONS,"PLIP_INTERACTION_UNSUPPORTED")
        m=lookup.get(int(interaction.findtext("resnr")))
        check(m and interaction.findtext("reschain")=="A" and AA.get(interaction.findtext("restype"))==m["aa"],
              "PLIP_XML_RESIDUE_MAPPING_FAILED")
        found.append(dict(m, interaction_type=interaction.tag, plip_id=interaction.get("id")))
    return {"status":"PARSED","qualification":"XML_AND_MAPPING_ONLY","contacts":found,
            "contact_count":len(found),"xml_sha256":digest(raw),"execution_verified":False}


def _graph_binding_request(directory, payload, am):
    from importlib.metadata import version
    pdbhash=sha(directory/"bound.pdb")
    req={"scope":"CPU_USER_SUPPLIED_POSE","expected_plip_version":version("plip"),
         "pdb_filename":"bound.pdb","sdf_filename":"ligand.sdf","atom_names":[a["export_name"] for a in am],
         "expected_smiles":payload["ligand_smiles"],"input_sha256":pdbhash,
         "sdf_sha256":sha(directory/"ligand.sdf"),"selected_coordinate_sha256":digest(payload["structure_text"].encode())}
    if payload.get("strict_native_graph_read"):
        req["strict_native_graph_read"] = True
    reqfile=directory/"graph-binding.json";reqfile.write_text(json.dumps(req))
    return reqfile, req


def _work(directory):
    from importlib.metadata import version
    import gemmi
    import plip.structure.preparation
    from openbabel import openbabel as ob
    from openbabel import _openbabel
    from rdkit import Chem, rdBase
    # Fixed sibling module only; user data never chooses an import name or path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import local_plip_worker
    raw=(directory/"input.json").read_bytes(); payload=json.loads(raw)
    os.environ["ASSIGN_INSTANCE_DATA_ROOT"]=str(directory)
    am,mapping=_pose(payload,directory)
    reqfile,req = _graph_binding_request(directory,payload,am)
    pdbhash = req["input_sha256"]
    local_plip_worker.run(reqfile)
    prior=json.loads((directory/"receipt.json").read_bytes());xml=directory/"report.xml"
    check(prior["graph_validation"]=="PASS" and prior["xml_sha256"]==sha(xml),"PLIP_GRAPH_OR_XML_BINDING_FAILED")
    contacts=parse_xml(xml.read_bytes(),mapping)["contacts"]
    r={"status":"PASS","provenance":"REAL_COMPUTED","scope":SCOPE,"method_version":METHOD,
       "input_origin":"USER_SUPPLIED","request_sha256":digest(raw),"xml_sha256":sha(xml),
       "input_sha256":{"structure":req["selected_coordinate_sha256"],"ligand_sdf":req["sdf_sha256"],"analyzed_pdb":pdbhash},
       "ligand_identity":Chem.MolToSmiles(Chem.MolFromSmiles(payload["ligand_smiles"])),
       "target_sequence_sha256":digest(payload["canonical_sequence"].encode()),
       "contacts":contacts,"contact_count":len(contacts),"canonical_coverage":[m["canonical_position"] for m in mapping],
       "atom_mapping":am,"residue_mapping":mapping,"tool_versions":{"plip":version("plip"),
       "openbabel":ob.OBReleaseVersion(),"rdkit":version("rdkit"),"gemmi":gemmi.__version__},
       "tool_sha256":{"entrypoint":sha(Path(__file__)),"graph_binding_worker":sha(Path(local_plip_worker.__file__)),
                      "plip_preparation":sha(Path(plip.structure.preparation.__file__)),
                      "openbabel_binding":sha(Path(_openbabel.__file__)), "rdkit_binding":sha(Path(rdBase.__file__)),
                      "gemmi_module":sha(Path(gemmi.__file__)),"interpreter":sha(Path(sys.executable))},
       "qualification":"Selected single protein chain and ligand only. Water, cofactors and partner chains excluded."}
    if "graph_read" in prior:
        r["graph_read"] = prior["graph_read"]
    (directory/FILES["receipt"]).write_text(json.dumps(r,sort_keys=True),encoding="utf8")


def compare(left,right):
    """Compare only two verified contact receipts on common canonical coverage."""
    check(all(r.get("status")=="PASS" and r.get("provenance")=="REAL_COMPUTED" and r.get("scope")==SCOPE
              and r.get("method_version")==METHOD for r in (left,right)),"PLIP_RESULTS_NOT_COMPARABLE")
    for field in ("target_sequence_sha256","tool_versions","tool_sha256"):
        check(left.get(field) and left[field]==right.get(field),"PLIP_RESULTS_NOT_COMPARABLE")
    from .plip_adapter import contact_jaccard
    cov=set(left["canonical_coverage"]) & set(right["canonical_coverage"])
    check(cov,"PLIP_NO_COMPARABLE_COVERAGE")
    return contact_jaccard(left["contacts"],right["contacts"],common_coverage=cov)


if __name__=="__main__":
    try:
        _work(Path(sys.argv[1]).resolve())
    except Exception as exc:
        message=str(exc)
        reason=message if re.fullmatch(r"[A-Z][A-Z0-9_]{2,90}",message) else "PLIP_INPUT_OR_TOOL_FAILURE"
        print("PLIP_ERROR "+reason)
        raise SystemExit(1)
