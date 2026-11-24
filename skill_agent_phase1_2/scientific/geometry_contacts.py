"""Observed heavy-atom proximity for a reviewed pose; no model inference or coordinate repair."""
from collections import defaultdict
from dataclasses import dataclass
from itertools import product
from math import dist, isfinite
from statistics import mean

from .experimental_cif import read_categories
from .m1_plip import AA, SIDE_CHAIN_ATOMS

THRESHOLDS = (3.5, 4.0, 4.5, 5.0)
PROTOCOL = "assign.observed-geometry.v1"
PRIMARY = 4.0
POS = "OBSERVED_CONTACT"
NEG = "CONFIRMED_NON_CONTACT"
UNKNOWN = "UNKNOWN"
ELEMENTS = set(("HE LI BE B C N O F NE NA MG AL SI P S CL AR K CA SC TI V CR MN FE CO NI CU ZN GA GE AS SE BR KR RB SR Y ZR NB MO TC RU RH PD AG CD IN SN SB TE I XE CS BA LA CE PR ND PM SM EU GD TB DY HO ER TM YB LU HF TA W RE OS IR PT AU HG TL PB BI PO AT RN FR RA AC TH PA U NP PU AM CM BK CF ES FM MD NO LR RF DB SG BH HS MT DS RG CN NH FL MC LV TS OG").split())


@dataclass(frozen=True)
class Atom:
    name: str
    element: str
    xyz: tuple
    alt: str
    occupancy: float
    serial: int


def atom_rows(raw, fmt):
    if fmt == "mmcif":
        for r in read_categories(raw, {"atom_site"}).get("atom_site", []):
            yield (int(r.get("pdbx_pdb_model_num", "1")), r["group_pdb"], r["auth_asym_id"],
                   int(r["auth_seq_id"]), r.get("pdbx_pdb_ins_code", ""), r["label_comp_id"],
                   Atom(r["label_atom_id"], r["type_symbol"].upper(),
                        tuple(float(r["cartn_" + k]) for k in "xyz"),
                        r.get("label_alt_id", ""), float(r["occupancy"]), int(r["id"])))
    elif fmt == "pdb":
        model = 1
        for line in raw.decode("ascii").splitlines():
            if line.startswith("MODEL "):
                model = int(line[10:14].strip())
            if line[:6] in {"ATOM  ", "HETATM"}:
                yield (model, line[:6].strip(), line[21].strip(), int(line[22:26]),
                       line[26].strip(), line[17:20].strip(),
                       Atom(line[12:16].strip(), line[76:78].strip().upper(),
                            tuple(float(line[k:k+8]) for k in (30, 38, 46)),
                            line[16].strip(), float(line[54:60]), int(line[6:11])))
    else:
        raise ValueError("UNKNOWN_COORDINATE_FORMAT")


def conformers(atoms):
    """Highest mean occupancy per conformer, retaining equally ranked alternatives."""
    shared = [a for a in atoms if not a.alt]
    labelled = defaultdict(list)
    for a in atoms:
        if a.alt:
            labelled[a.alt].append(a)
    if not labelled:
        alternatives = [("", shared)]
    else:
        scores = {alt:mean(a.occupancy for a in group) for alt,group in labelled.items()}
        alternatives = [(alt, shared + labelled[alt]) for alt in sorted(scores)
                        if abs(scores[alt] - max(scores.values())) <= 1e-8]
    if len(alternatives) > 8:
        raise ValueError("TOO_MANY_ALTERNATE_CONFORMERS")
    for _, group in alternatives:
        if len(group) != len({a.name for a in group}):
            raise ValueError("ATOM_IDENTITY_AMBIGUOUS")
    return alternatives


def distance_analysis(raw, fmt, review):
    if len(raw) > 10_000_000 or not 0 < len(review["mapping"]) <= 5000:
        raise ValueError("GEOMETRY_INPUT_LIMIT")
    ligand = review["ligand"]
    instance = (ligand["chain"], ligand["auth_seq_id"], ligand["insertion_code"], ligand["resname"])
    chain = review["receptor_chain"]
    ligand_atoms, residues = [], defaultdict(list)
    model_seen = set()
    for model, group, ch, num, ins, name, atom in atom_rows(raw, fmt):
        model_seen.add(model)
        if model != review["model"]:
            continue
        is_ligand = (ch, num, ins, name) == instance
        if not is_ligand and not (group == "ATOM" and ch == chain):
            continue
        if not isfinite(atom.occupancy) or not (0 <= atom.occupancy <= 1):
            raise ValueError("INVALID_ATOM_OCCUPANCY")
        if atom.element in {"H", "D", "T"} or atom.occupancy == 0:
            continue
        if atom.element not in ELEMENTS or not all(isfinite(x) for x in atom.xyz):
            raise ValueError("UNVERIFIED_ATOM_ELEMENT_OR_POSITION")
        if is_ligand:
            ligand_atoms.append(atom)
        else:
            residues[(ch,num,ins,name)].append(atom)
    if review["model"] not in model_seen:
        raise ValueError("BOUND_MODEL_MISSING")
    names = set(review["ligand_names"])
    ligands = conformers(ligand_atoms)
    if len(names) != ligand["heavy_atoms"] or not 0 < len(names) <= 500:
        raise ValueError("LIGAND_HEAVY_ATOMS_UNVERIFIED")
    if any({a.name for a in group} != names for _,group in ligands):
        raise ValueError("LIGAND_INSTANCE_OR_CONFORMER_INCOMPLETE")

    rows = []
    for site in sorted(review["mapping"], key=lambda row:row["canonical_position"]):
        key = (chain,site["auth_seq_id"],site["insertion_code"])
        row = {k:site[k] for k in ("canonical_position","chain","auth_seq_id","insertion_code","aa")}
        row["states"] = {str(t):UNKNOWN for t in THRESHOLDS}
        matching = [(resname, atoms) for (c,n,i,resname), atoms in residues.items() if (c,n,i)==key]
        if not matching or site["chain"] != chain or site.get("excluded_reason"):
            row["reason"] = site.get("excluded_reason") or "UNOBSERVED_OR_UNMAPPED"
        elif len(matching) != 1 or AA.get(matching[0][0]) != site["aa"]:
            row["reason"] = "RESIDUE_IDENTITY_MISMATCH"
        else:
            resname, atoms = matching[0]
            expected = {"N","CA","C","O"} | set(SIDE_CHAIN_ATOMS[resname].split())
            results = []
            receptor_variants = conformers(atoms)
            for (p_alt, group), (l_alt, lig) in product(receptor_variants, ligands):
                if any(a.element != a.name[0] for a in group):
                    raise ValueError("RECEPTOR_ELEMENT_MISMATCH")
                missing = sorted(expected - {a.name for a in group})
                d,p,l = min(((dist(a.xyz,b.xyz),a,b) for a in group for b in lig),
                            key=lambda v:(v[0],v[1].name,v[2].name,v[1].serial,v[2].serial))
                results.append((d,p,l,missing,p_alt,l_alt))
            d,p,l,_,pa,la = results[0]
            row.update(distance_angstrom=d, protein_atom=p.name, ligand_atom=l.name,
                       protein_serial=p.serial, ligand_serial=l.serial, protein_xyz=p.xyz, ligand_xyz=l.xyz,
                       protein_alt=pa, ligand_alt=la, conformer_count=len(results),
                       alternate_distance_range=[min(v[0] for v in results),max(v[0] for v in results)],
                       missing_atoms=sorted({atom for result in results for atom in result[3]}))
            row["reason"] = "PARTIAL_SIDE_CHAIN_OR_BACKBONE" if row["missing_atoms"] else "COMPLETE_OBSERVED_RESIDUE"
            if len(results)>1:
                row["altloc_policy"] = "TIED_CONFORMERS_REQUIRE_CONCORDANCE"
            for t in THRESHOLDS:
                states = {POS if v[0] <= t else UNKNOWN if v[3] else NEG for v in results}
                row["states"][str(t)] = states.pop() if len(states)==1 else UNKNOWN
        rows.append(row)
    return {"method":"HEAVY_ATOM_DISTANCE","thresholds":list(THRESHOLDS),"primary_threshold":PRIMARY,
            "rows":rows,"status":"COMPUTED","provenance":"REAL_COMPUTED"}
