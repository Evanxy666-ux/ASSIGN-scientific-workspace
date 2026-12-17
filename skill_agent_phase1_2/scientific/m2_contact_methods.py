"""Compare registered M2 poses using original-coordinate method results."""
from itertools import combinations
from collections import defaultdict
import xml.etree.ElementTree as ET

from . import contact_comparison as pair, geometry_contacts as geometry, m1_plip
from .contracts import digest

DISTANCE = "HEAVY_ATOM_DISTANCE"
PLIP = "PLIP_CHEMICAL"
SCOPE = "assign.m2.canonical-ternary.v1"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def review_geometry(pose, coordinates):
    from hashlib import sha256
    native = pose.get("source_type") == "M2_STANDARD_BOLTZ"
    if native:
        require(pose.get("native_review_version") == "assign.native-input-instance.v1"
                and pose.get("layer") == "STRUCTURE_STAGE" and pose.get("geometry_qualification") == "QUALIFIED",
                "QUALIFIED_NATIVE_GEOMETRY_REQUIRED")
    else:
        require(pose.get("format") == "pdb" and pose.get("layer") == "SELECTED_AFFINITY_SAMPLE_RECONSTRUCTED_COMPLEX",
                "QUALIFIED_SELECTED_POSE_REQUIRED")
    require(pose.get("scope_type") == "M2_PREDICTION" and pose.get("mapping"), "QUALIFIED_SELECTED_POSE_REQUIRED")
    fmt = "mmcif" if native else "pdb"
    source_sha = pose["artifacts"]["coordinates" if native else "structure"]
    require(sha256(coordinates).hexdigest() == source_sha, "CONTACT_SOURCE_HASH_MISMATCH")
    inst = pose["ligand_instance"]
    ident = (inst["model"], inst["chain"], inst["resseq"], inst.get("insertion_code", ""), inst["resname"])
    atoms = [a for model, rec, chain, num, ins, res, a in geometry.atom_rows(coordinates, fmt)
             if rec == "HETATM" and (model, chain, num, ins, res) == ident and a.element not in {"H","D","T"}]
    require(atoms and len({a.name for a in atoms}) == len(atoms), "LIGAND_INSTANCE_OR_ATOMS_AMBIGUOUS")
    return {"source_sha256": source_sha, "method": DISTANCE, "model": inst["model"],
            "ligand": {"chain":inst["chain"], "resname":inst["resname"], "auth_seq_id":inst["resseq"],
                       "insertion_code":inst.get("insertion_code",""), "heavy_atoms":len(atoms)},
            "ligand_names": [a.name for a in atoms], "mapping":pose["mapping"],
            "receptor_chain": pose["protein_chain"]}


def complete_residues(coordinates, chain, model):
    atoms = defaultdict(list)
    for m, kind, ch, number, ins, residue, atom in geometry.atom_rows(coordinates, 'pdb'):
        if m == model and kind == 'ATOM' and ch == chain and atom.occupancy > 0 and atom.element not in {'H','D','T'}:
            atoms[(number,ins,residue)].append(atom)
    complete = set()
    for (number,ins,residue), group in atoms.items():
        if residue not in geometry.SIDE_CHAIN_ATOMS:
            continue
        needed = {'N','CA','C','O'} | set(geometry.SIDE_CHAIN_ATOMS[residue].split())
        if all(needed <= {a.name for a in conformer} for _,conformer in geometry.conformers(group)):
            complete.add((number,ins,geometry.AA[residue]))
    return complete


def replay(pose, xml, receipt, coordinates):
    from hashlib import sha256
    evidence = pose["artifacts"]
    require(receipt.get("input_sha256") == evidence["structure"] and
            receipt.get("xml_sha256") == sha256(xml).hexdigest() == evidence["contacts_xml"],
            "PLIP_REPLAY_SOURCE_MISMATCH")
    mapping = [dict(row, export_resseq=row["auth_seq_id"]) for row in pose["mapping"]
               if row["auth_seq_id"] is not None]
    parsed = m1_plip.parse_xml(xml, mapping)
    root = ET.fromstring(xml)
    site = next((s for s in root.findall(".//bindingsite")
                 if [s.findtext("identifiers/"+f) for f in ("hetid","chain","position")]==["LIG","B","1"]), None)
    require(site is not None and (site.findtext("identifiers/inchikey") or "").strip() == pose["ligand_inchikey"],
            "PLIP_REPLAY_IDENTITY_MISMATCH")
    version = root.findtext("plipversion")
    require(bool(version), "PLIP_REPLAY_VERSION_MISSING")
    positive = {r["canonical_position"] for r in parsed["contacts"]}
    # The XML makes an explicit, mapped contact statement for some binding-site residues.
    # Silence outside the recorded binding site is unknown.
    negative = set()
    complete = complete_residues(coordinates, pose['protein_chain'], pose['ligand_instance']['model'])
    mapped = {(str(r["auth_seq_id"])+r["chain"], r["aa"]):r["canonical_position"] for r in mapping
              if (r['auth_seq_id'],r['insertion_code'],r['aa']) in complete}
    for residue in site.findall("bs_residues/bs_residue"):
        key = ((residue.text or "").strip(), m1_plip.AA.get(residue.get("aa")))
        if residue.get("contact","").lower() == "false" and key in mapped:
            negative.add(mapped[key])
    require(not positive.intersection(negative), "PLIP_REPLAY_CONFLICTING_RESIDUE_STATES")
    rows = []
    for row in pose["mapping"]:
        p = row["canonical_position"]
        state = geometry.POS if p in positive else geometry.NEG if p in negative else geometry.UNKNOWN
        rows.append({**row, "observed":row["auth_seq_id"] is not None,
                     "states":{"plip":state}, "reason":"XML_EXPLICIT_SITE" if state != geometry.UNKNOWN
                     else "NO_VERIFIED_XML_DECISION"})
    return {"status":"COMPUTED", "method":PLIP, "provenance":"HISTORICAL_XML_REPLAY",
            "execution_verified":False, "method_version":"historical-plip-xml/"+version,
            "thresholds":[], "rows":rows, "contacts":parsed["contacts"], "xml_sha256":evidence["contacts_xml"]}


def qualify(analyses, threshold):
    require(2 <= len(analyses) <= 4 and len({a["pose_id"] for a in analyses}) == len(analyses),
            "DISTINCT_QUALIFIED_ANALYSES_REQUIRED")
    native = any(a.get("source_type") == "M2_STANDARD_BOLTZ" for a in analyses)
    fields = ("research_id", "accession", "species", "method", "protocol", "scope_contract", "method_version")
    if native:
        for a in analyses:
            require(a.get("source_type") in ("M2_STANDARD_BOLTZ", "EXPERIMENTAL_COMPLEX") and
                    a.get("source_review") and a.get("sequence_sha256") and a.get("mapping_basis"),
                    "NATIVE_OR_EXPERIMENTAL_REVIEW_REQUIRED")
        mapped = {}
        for a in analyses:
            for row in a["rows"]:
                p, aa = row["canonical_position"], row.get("aa")
                require(aa and mapped.setdefault(p, aa) == aa, "CANONICAL_AMINO_ACID_CONFLICT")
        if analyses[0]["method"] == PLIP:
            require(all(a.get("tool_sha256") == analyses[0].get("tool_sha256") and a.get("tool_sha256")
                        for a in analyses), "PLIP_TOOL_DEFINITION_MISMATCH")
    else:
        fields += ("sequence_sha256", "mapping_basis", "seed")
    for a in analyses:
        require(a["status"] == "COMPUTED" and a["scope_contract"] == SCOPE,
                "M2_METHOD_RESULT_REQUIRED")
        require(all(a.get(f) is not None and a[f] == analyses[0][f] for f in fields),
                "CONTACT_PROTOCOL_OR_SCOPE_MISMATCH")
    method = analyses[0]["method"]
    require((method == DISTANCE and threshold in geometry.THRESHOLDS)
            or (method == PLIP and threshold is None), "CONTACT_METHOD_OR_THRESHOLD_MISMATCH")


def compare_pair(left, right, threshold, lineage, scope=None):
    qualify([left,right], threshold)
    role = "/".join(sorted((left["role"],right["role"])))
    result = pair.compare_scoped(left, right, threshold, role, scope)
    result.update(scope_kind="PAIRWISE" if scope is None else "GROUP_COMMON",
                  input_hashes=[left["result_sha256"], right["result_sha256"]])
    for p,d in ((0,1),(1,0)):
        members=(left,right)
        if (members[p]["molecule_id"],members[d]["molecule_id"]) not in lineage:
            continue
        sides=(result["left"],result["right"])
        count=sides[p]["retained_count"]
        result["parent_change"]={"parent":members[p]["pose_id"],"derivative":members[d]["pose_id"],
            "parent_contact_count_in_scope":count,"shared":result["shared"],"lost":sides[p]["only"],
            "gained":sides[d]["only"],"ratio":len(result["shared"])/count if count else None}
    return result


def group(analyses, lineage):
    members=sorted(analyses,key=lambda a:a["pose_id"])
    method=members[0]["method"]
    thresholds=geometry.THRESHOLDS if method==DISTANCE else (None,)
    layers=[]
    for threshold in thresholds:
        qualify(members,threshold)
        indexed=[pair.index(a,threshold)[0] for a in members]
        decided=[{p for p,(state,_) in states.items() if state!=geometry.UNKNOWN} for states in indexed]
        common=set.intersection(*decided)
        all_positions=set.union(*(set(m) for m in indexed))
        exclusions={str(p):{a["pose_id"]:states.get(p,(geometry.UNKNOWN,"OUTSIDE_SCOPE"))[1]
                        for a,states,allowed in zip(members,indexed,decided) if p not in allowed}
                    for p in sorted(all_positions-common)}
        cells=[]
        for left,right in combinations(members,2):
            r=compare_pair(left,right,threshold,lineage,common)
            cells.append({"left_id":left["id"],"right_id":right["id"],
                          **{k:r[k] for k in ("status","reason","jaccard","shared","union","intersection_size",
                             "union_size","parent_change") if k in r}})
        layers.append({"threshold":threshold,"common":sorted(common),"excluded":exclusions,"pairs":cells,
                       "fingerprint":{str(p):[s.get(p,(geometry.UNKNOWN,""))[0] for s in indexed]
                                      for p in sorted(all_positions)}})
    return {"method":method,"scope_kind":"GROUP_COMMON","members":[a["pose_id"] for a in members],
            "analyses":[a["id"] for a in members],"scope_hash":digest([SCOPE,[a["result_sha256"] for a in members]]),
            "layers":layers}
