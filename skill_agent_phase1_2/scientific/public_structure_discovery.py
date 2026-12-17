"""Discover deposited complexes by accession; validate each selected experimental instance."""
from collections import defaultdict
import gzip
from hashlib import sha256
from io import BytesIO
import json
from math import dist, isfinite
import re
from urllib.parse import urlencode

from .experimental_cif import read_categories

SEARCH = "https://search.rcsb.org/rcsbsearch/v2/query?"
DATA = "https://data.rcsb.org/graphql?"
ENTRY = re.compile(r"[0-9][A-Z0-9]{3}")
CCD = re.compile(r"[A-Z0-9]{1,5}")
KEY = re.compile(r"[A-Z]{14}-[A-Z]{10}-[A-Z]")
METHOD = "ASSIGN_PUBLIC_COMPLEX_V1"
GQL = """{ entries(entry_ids: IDS) { rcsb_id struct { title }
exptl { method } rcsb_entry_info { resolution_combined }
polymer_entities { rcsb_polymer_entity_container_identifiers { entity_id auth_asym_ids reference_sequence_identifiers { database_name database_accession } }
rcsb_entity_source_organism { ncbi_scientific_name } rcsb_polymer_entity { pdbx_description } }
nonpolymer_entities { nonpolymer_comp { chem_comp { id name formula_weight } rcsb_chem_comp_descriptor { InChIKey SMILES_stereo } } } } }"""


def discover(transport, accession, species, references=()):
    from . import public_structure_pdbe as pdbe
    try:
        return discover_rcsb(transport, accession, species, references)
    except ValueError as exc:
        if not pdbe.unavailable(exc):
            raise
        return pdbe.discover(transport, accession, species, exc)


def discover_rcsb(transport, accession, species, references=()):
    if not re.fullmatch(r"[A-Z0-9]{6,10}(?:-[0-9]{1,3})?", accession) or not species.strip():
        raise ValueError("VERIFIED_ACCESSION_AND_SPECIES_REQUIRED")
    def term(attribute, value, service="text", operator="exact_match"):
        return {"type":"terminal","service":service,"parameters":{
            "attribute":attribute,"operator":operator,"value":value}}
    target = term("rcsb_polymer_entity_container_identifiers.reference_sequence_identifiers.database_accession", accession)
    keys = sorted({r["identity"]["full_inchikey"] for r in references
                   if KEY.fullmatch(r.get("identity",{}).get("full_inchikey",""))})[:12]
    queries = []
    if keys:
        queries.append(("reference_identity", {"type":"group","logical_operator":"and","nodes":[
            target, term("rcsb_chem_comp_descriptor.InChIKey",keys,"text_chem","in")]}))
    queries.append(("target_accession", target))
    ids, receipts, coverage, limitations = [], [], [], []
    for branch, query in queries:
        body={"query":query,"return_type":"entry","request_options":{
            "paginate":{"start":0,"rows":30},"results_content_type":["experimental"]}}
        try:
            raw, receipt = transport.read("rcsb",SEARCH+urlencode({"json":json.dumps(body,separators=(",",":"))}))
            result = json.loads(raw) if raw.strip() else {}
        except ValueError as exc:
            if str(exc) in {"CANCELLED","PUBLIC_RESPONSE_UNAVAILABLE:0","RETRY_AFTER_PENDING"}: raise
            if branch=="target_accession": raise
            limitations.append({"branch":branch,"reason":str(exc)[:120]})
            continue
        receipts.append(receipt)
        hits = [r["identifier"].upper() for r in result.get("result_set",[]) if ENTRY.fullmatch(r.get("identifier","").upper())]
        ids = list(dict.fromkeys([*ids,*hits]))[:30]
        coverage.append({"branch":branch,"returned":len(hits),"available":result.get("total_count",0)})
    if not ids:
        return {"items":[],"receipts":receipts,"coverage":coverage,"limitations":limitations}
    result, receipt=transport.json("rcsb",DATA+urlencode({"query":GQL.replace("IDS",json.dumps(ids))}))
    receipts.append(receipt)
    if result.get("errors") or not isinstance(result.get("data",{}).get("entries"),list):
        raise ValueError("RCSB_ENTRY_METADATA_UNAVAILABLE")
    items=[]
    for entry in result["data"]["entries"]:
        if not entry or entry.get("rcsb_id") not in ids: continue
        receptors=[]
        for ent in entry.get("polymer_entities") or []:
            ident=ent["rcsb_polymer_entity_container_identifiers"]
            species_set={o.get("ncbi_scientific_name","").casefold() for o in ent.get("rcsb_entity_source_organism") or []}
            refs=ident.get("reference_sequence_identifiers") or []
            if species.casefold() in species_set and any(r.get("database_accession")==accession and r.get("database_name")=="UniProt" for r in refs):
                receptors.append({"entity":ident["entity_id"],"chains":ident["auth_asym_ids"],
                                  "construct":ent["rcsb_polymer_entity"]["pdbx_description"],"accessions":refs})
        if not receptors: continue
        ligands=[]
        for ent in entry.get("nonpolymer_entities") or []:
            comp=ent.get("nonpolymer_comp") or {}
            info=comp.get("chem_comp") or {}
            if not CCD.fullmatch(info.get("id","")): continue
            descriptor=comp.get("rcsb_chem_comp_descriptor") or {}
            ligands.append({"ccd":info["id"],"name":info.get("name"),"mass":info.get("formula_weight"),
                            "inchikey":descriptor.get("InChIKey"),"smiles":descriptor.get("SMILES_stereo")})
        ligands.sort(key=lambda l:(l["inchikey"] not in keys, -(l["mass"] or 0),l["ccd"]))
        items.append({"entry":entry["rcsb_id"],"accession":accession,"species":species,
            "title":entry["struct"]["title"],"experimental_method":[e["method"] for e in entry.get("exptl") or []],
            "resolution":entry["rcsb_entry_info"].get("resolution_combined"),"receptors":receptors,"ligands":ligands,
            "pharmacological_state":"NOT_VERIFIED","source_url":"https://www.rcsb.org/structure/"+entry["rcsb_id"]})
    items.sort(key=lambda e:(not any(l["inchikey"] in keys for l in e["ligands"]),not bool(e["ligands"]),ids.index(e["entry"])))
    return {"items":items,"receipts":receipts,"coverage":coverage,"limitations":limitations}


def source_bytes(compressed):
    if len(compressed)>32*1024**2: raise ValueError("COMPRESSED_COORDINATE_LIMIT")
    with gzip.GzipFile(fileobj=BytesIO(compressed)) as f:
        raw=f.read(128*1024**2+1)
    if len(raw)>128*1024**2: raise ValueError("DECOMPRESSED_COORDINATE_LIMIT")
    if len(raw)>16*1024**2: raise ValueError("EXISTING_VIEWER_COORDINATE_SIZE_LIMIT")
    return raw


def xyz(atom):
    pos=tuple(float(atom["cartn_"+axis]) for axis in "xyz")
    if not all(isfinite(v) for v in pos): raise ValueError("INVALID_ATOM_COORDINATE")
    return pos


def scope(raw, entry, ccd, chain, canonical_sequence=None):
    """Resolve one deposited receptor chain and an observed ligand touching its target-mapped region."""
    cats=read_categories(raw,{"entry","struct_ref","struct_ref_seq","atom_site","entity_poly","entity_src_gen","entity_src_nat",
                              "pdbx_unobs_or_zero_occ_atoms","pdbx_unobs_or_zero_occ_residues","struct_ref_seq_dif",
                              "chem_comp_atom","chem_comp_bond","struct_conn"})
    if [r["id"].upper() for r in cats.get("entry",[])]!=[entry["entry"]]: raise ValueError("ENTRY_IDENTITY_MISMATCH")
    entities=[r for r in entry["receptors"] if chain in r["chains"]]
    if len(entities)!=1: raise ValueError("RECEPTOR_CHAIN_UNRESOLVED")
    entity=entities[0]["entity"]
    bind={r["id"] for r in cats.get("struct_ref",[]) if r.get("entity_id")==entity
          and r.get("pdbx_db_accession")==entry["accession"] and r.get("db_name","").upper() in {"UNP","UNIPROT"}}
    source_organisms={r.get("pdbx_gene_src_scientific_name","").casefold()
                      for r in cats.get("entity_src_gen",[]) if r.get("entity_id")==entity}
    source_organisms.update(r.get("pdbx_organism_scientific","").casefold() for r in cats.get("entity_src_nat",[]) if r.get("entity_id")==entity)
    if entry["species"].casefold() not in source_organisms:raise ValueError("DEPOSITED_RECEPTOR_SPECIES_NOT_CONFIRMED")
    sequence=next((r["pdbx_seq_one_letter_code_can"] for r in cats.get("entity_poly",[]) if r["entity_id"]==entity),"")
    sequence="".join(sequence.split())
    if not sequence:raise ValueError("DEPOSITED_POLYMER_SEQUENCE_MISSING")
    mapping={}
    accepted_segments=[]
    for segment in cats.get("struct_ref_seq",[]):
        if segment.get("ref_id") not in bind or chain not in [x.strip() for x in segment.get("pdbx_strand_id","").split(",")]:continue
        try:
            a,b,c,d=[int(segment[k]) for k in ("seq_align_beg","seq_align_end","db_align_beg","db_align_end")]
        except (ValueError,KeyError):continue
        if 0<a<=b<=len(sequence) and b-a==d-c and c>0 and b-a<10000:
            accepted_segments.append(segment)
            for pos in range(a,b+1):
                canonical=c+pos-a
                if pos in mapping and mapping[pos]!=canonical: raise ValueError("AMBIGUOUS_RECEPTOR_MAPPING")
                mapping[pos]=canonical
    if not mapping:raise ValueError("NO_TARGET_MAPPED_REGION")
    # Coordinate display retains deposited engineered residues. Count substitutions
    # separately from the sequence-matched positions used in scientific reviews.
    discrepancies=[]
    if canonical_sequence:
        for label_pos,canonical_pos in mapping.items():
            if canonical_pos>len(canonical_sequence): raise ValueError("TARGET_SEQUENCE_RANGE_MISMATCH")
            construct_aa=sequence[label_pos-1]
            canonical_aa=canonical_sequence[canonical_pos-1]
            if construct_aa!=canonical_aa:
                discrepancies.append({"label_seq_id":label_pos,"canonical_position":canonical_pos,
                                      "construct_aa":construct_aa,"canonical_aa":canonical_aa})
    atoms=cats.get("atom_site",[])
    if {r.get("pdbx_pdb_model_num","1") for r in atoms}!={"1"}:raise ValueError("DISPLAY_REQUIRES_SINGLE_MODEL")
    receptor=[]; instances=defaultdict(list); coverage=set()
    for atom in atoms:
        if atom.get("occupancy","1") and float(atom.get("occupancy","1"))<=0:continue
        if atom["auth_asym_id"]==chain and atom.get("label_entity_id")==entity and atom.get("label_seq_id","").isdigit():
            position=mapping.get(int(atom["label_seq_id"]))
            if position:
                receptor.append(atom);coverage.add(position)
        elif atom["group_pdb"]=="HETATM" and atom["label_comp_id"]==ccd:
            instances[(atom["auth_asym_id"],int(atom["auth_seq_id"]),atom.get("pdbx_pdb_ins_code",""),
                       atom["label_asym_id"])].append(atom)
    if not receptor or not instances:raise ValueError("TARGET_OR_LIGAND_COORDINATES_MISSING")
    # A registered instance must occur in the observed target region, including across author chains.
    from math import floor
    cells=defaultdict(list)
    for atom in receptor:
        if atom["type_symbol"].upper() in {"H","D"}:continue
        p=xyz(atom);cells[tuple(floor(v/7) for v in p)].append(p)
    from itertools import product
    hits=[]
    for identity,rows in instances.items():
        nearest_for_instance=float("inf")
        for atom in rows:
            if atom["type_symbol"].upper() in {"H","D"}:continue
            p=xyz(atom);grid=tuple(floor(v/7) for v in p)
            for dx,dy,dz in product((-1,0,1),repeat=3):
                for q in cells.get((grid[0]+dx,grid[1]+dy,grid[2]+dz),()):
                    nearest_for_instance=min(nearest_for_instance,dist(p,q))
        if nearest_for_instance<=7: hits.append((nearest_for_instance,identity,rows))
    if not hits:raise ValueError("LIGAND_OUTSIDE_OBSERVED_TARGET_REGION")
    nearest,instance,ligand=min(hits,key=lambda item:(item[0],item[1]))
    # Covalent adducts require chemistry for the actual attachment. An isolated CCD model is insufficient.
    covalent = False
    for link in cats.get("struct_conn", []):
        if not link.get("conn_type_id", "").lower().startswith(("covale", "disulf")):
            continue
        for side in ("ptnr1", "ptnr2"):
            if (link.get(side + "_label_asym_id") == instance[3]
                    and link.get(side + "_label_comp_id") == ccd):
                covalent = True
    graph = {"component_atoms": [r for r in cats.get("chem_comp_atom", []) if r.get("comp_id") == ccd],
             "component_bonds": [r for r in cats.get("chem_comp_bond", []) if r.get("comp_id") == ccd],
             "covalent_attachment": covalent}
    lines=[]
    for group,rows in (("ATOM",receptor),("HETATM",ligand)):
        for a in rows:
            ch=a["auth_asym_id"];ins=a.get("pdbx_pdb_ins_code","");alt=a.get("label_alt_id","")
            number=int(a["auth_seq_id"]);serial=int(a["id"]);res=a.get("auth_comp_id") or a["label_comp_id"]
            atom=a.get("auth_atom_id") or a["label_atom_id"];coords=xyz(a)
            if (len(ch)!=1 or len(res)>3 or len(alt)>1 or len(ins)>1 or not -999<=number<=9999
                    or serial>99999 or len(atom)>4 or any(len(f"{v:8.3f}")>8 for v in coords)):
                raise ValueError("INSTANCE_EXCEEDS_EXISTING_VIEWER_SCOPE_FORMAT")
            lines.append(f"{group:6}{serial:5d} {atom:>4}{alt:1}{res:>3} {ch}{number:4d}{ins:1}   "+
                         "".join(f"{v:8.3f}" for v in coords)+f"{float(a.get('occupancy') or 1):6.2f}{float(a.get('b_iso_or_equiv') or 0):6.2f}          {a['type_symbol']:>2}")
    scientific_mapping=[]
    if canonical_sequence:
        by_position=defaultdict(set)
        for atom in receptor:
            pos=mapping[int(atom["label_seq_id"])]
            by_position[pos].add((int(atom["auth_seq_id"]),atom.get("pdbx_pdb_ins_code","")))
        excluded={row["canonical_position"] for row in discrepancies}
        for pos in sorted(set(mapping.values())):
            sites=by_position.get(pos,set())
            site=next(iter(sites)) if len(sites)==1 else (None,"")
            scientific_mapping.append({"canonical_position":pos,"chain":chain,"auth_seq_id":site[0],
               "insertion_code":site[1],"aa":canonical_sequence[pos-1],
               "excluded_reason":"ENGINEERED_SUBSTITUTION" if pos in excluded else "UNRESOLVED_SITE" if len(sites)!=1 else None})
    return {"scientific_mapping":scientific_mapping,"preview":("\n".join(lines)+"\nEND\n").encode(),"ligand":ligand,"instance":instance,"component_graph":graph,
            "coverage":sorted(coverage),"mapped_scope":sorted(set(mapping.values())),"chain":chain,
            "sequence_substitutions":discrepancies,
            "nearest":nearest,"alternative_instances":len(hits),"sequence_segments":accepted_segments,
            "construct_sequence_sha256":sha256(sequence.encode()).hexdigest(),
            "unobserved_mapped_positions":sorted(set(mapping.values())-coverage),
            "reported_missing_atoms":[r for r in cats.get("pdbx_unobs_or_zero_occ_atoms",[]) if r.get("auth_asym_id")==chain],
            "reported_missing_residues":[r for r in cats.get("pdbx_unobs_or_zero_occ_residues",[]) if r.get("auth_asym_id")==chain],
            "sequence_discrepancies":[r for r in cats.get("struct_ref_seq_dif",[]) if r.get("pdbx_pdb_strand_id")==chain]}


def ccd_descriptors(raw, code):
    cats=read_categories(raw,{"chem_comp","pdbx_chem_comp_descriptor"})
    if [v["id"] for v in cats.get("chem_comp",[])]!=[code]:raise ValueError("CCD_IDENTITY_MISMATCH")
    descriptors=[d for d in cats.get("pdbx_chem_comp_descriptor",[]) if d["comp_id"]==code]
    keys={d["descriptor"] for d in descriptors if d["type"].upper()=="INCHIKEY" and KEY.fullmatch(d["descriptor"])}
    if len(keys)!=1:raise ValueError("CCD_IDENTITY_UNRESOLVED")
    return {"full_inchikey":keys.pop(),"smiles":[d["descriptor"] for d in descriptors if d["type"].upper()=="SMILES_CANONICAL"]}
