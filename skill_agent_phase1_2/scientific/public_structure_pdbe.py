"""Bounded PDBe metadata discovery from the target's official UniProt PDB cross-references."""
import re
from math import isfinite

from .public_structure_discovery import CCD, ENTRY, KEY

PDBE = "https://www.ebi.ac.uk/pdbe"
METHODS = {"X-ray": "X-ray diffraction", "EM": "Electron microscopy",
           "Neutron": "Neutron diffraction", "Electron diffraction": "Electron diffraction"}


def unavailable(reason):
    return (str(reason).startswith("PUBLIC_RESPONSE_UNAVAILABLE:")
            or str(reason) in {"RCSB_ENTRY_METADATA_UNAVAILABLE", "RETRY_AFTER_PENDING"})


def ranked_entries(target):
    entries = {}
    for link in target.get("uniProtKBCrossReferences", []):
        code = (link.get("id") or "").upper()
        if link.get("database") != "PDB" or not ENTRY.fullmatch(code):
            continue
        attrs = {v.get("key"): v.get("value", "") for v in link.get("properties", [])}
        method = METHODS.get(attrs.get("Method"))
        if method is None:
            continue
        # UniProt ranges can describe several chains in one segment ("A/B=1-20").
        chains = set()
        for item in attrs.get("Chains", "").split(","):
            label, sep, region = item.strip().partition("=")
            if sep and re.fullmatch(r"\d+-\d+",region.strip()):
                chains.update(ch for ch in label.strip().split("/") if re.fullmatch(r"[A-Za-z0-9]{1,10}",ch))
        if not chains:
            continue
        match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:Å|A)?", attrs.get("Resolution","").strip())
        res = float(match[1]) if match else None
        entries[code] = {"entry":code,"chains":sorted(chains),"method":method,"resolution":res,
                         "mapping":attrs.get("Chains")}
    return sorted(entries.values(), key=lambda e:(e["resolution"] or float("inf"), e["entry"]))


def ligand_names(record):
    name = record.get("molecule_name") or []
    return ", ".join(str(v) for v in name) if isinstance(name,list) else str(name)


def discover(transport, accession, species, prior_error):
    target, tr = transport.json("uniprot", f"https://rest.uniprot.org/uniprotkb/{accession}.json")
    if (target.get("primaryAccession") != accession
            or (target.get("organism") or {}).get("scientificName","").casefold() != species.casefold()):
        raise ValueError("UNIPROT_TARGET_OR_SPECIES_MISMATCH")
    ranked = ranked_entries(target)
    receipts, items = [tr], []
    limits = [{"branch":"rcsb_primary","reason":str(prior_error)[:140]}]
    attempted = 0
    for summary in ranked[:2]:
        code = summary["entry"].lower()
        try:
            doc, rec = transport.json("rcsb",f"{PDBE}/api/pdb/entry/molecules/{code}")
        except ValueError as exc:
            if unavailable(exc) and items:
                limits.append({"branch":"pdbe_molecules","reason":str(exc),"entry":code.upper()})
                break
            raise
        receipts.append(rec)
        attempted += 1
        if not isinstance(doc.get(code),list):
            limits.append({"branch":"pdbe_molecules","entry":code.upper(),"reason":"MISSING_ENTITY_METADATA"})
            continue
        receptors, ligands = [], []
        for entity in doc[code]:
            kind = (entity.get("molecule_type") or "").casefold()
            if kind.startswith("polypeptide"):
                chains = sorted(set(entity.get("in_chains") or []) & set(summary["chains"]))
                if chains and entity.get("entity_id") is not None:
                    receptors.append({"entity":str(entity["entity_id"]),"chains":chains,
                        "construct":ligand_names(entity),"accessions":[{"database_name":"UniProt","database_accession":accession}]})
            elif kind == "bound":
                for ccd in entity.get("chem_comp_ids") or []:
                    if isinstance(ccd,str) and CCD.fullmatch(ccd):
                        mass = entity.get("weight")
                        ligands.append({"ccd":ccd,"name":ligand_names(entity) or ccd,
                            "mass":mass if isinstance(mass,(int,float)) and isfinite(mass) else None,
                            "inchikey":None,"smiles":None})
        if not receptors:
            limits.append({"branch":"pdbe_molecules","entry":code.upper(),"reason":"RECEPTOR_CHAIN_UNRESOLVED"})
            continue
        ligands.sort(key=lambda l:(-(l["mass"] or 0),l["ccd"]))
        items.append({"entry":code.upper(),"accession":accession,"species":species,
            "title":receptors[0]["construct"],"experimental_method":[summary["method"]],
            "resolution":[summary["resolution"]] if summary["resolution"] is not None else [],
            "receptors":receptors,"ligands":ligands,"source_url":f"{PDBE}/entry/pdb/{code}",
            "discovery_source":"UNIPROT_PDBE","mapping_evidence":summary["mapping"],
            "pharmacological_state":"NOT_VERIFIED","metadata_receipts":[tr["sha256"],rec["sha256"]]})
    return {"items":items,"receipts":receipts,"limitations":limits,
            "coverage":[{"branch":"uniprot_pdbe","available":len(ranked),"examined":attempted,
                         "returned":len(items),"not_examined":len(ranked)-attempted}]}


def ccd_descriptor(data, ccd):
    # PDBe's single-compound endpoint keys its response by CCD ID. Some historic
    # variants repeat that ID in the row. Both identities must agree if present.
    if not isinstance(data, dict) or len(data) != 1 or not CCD.fullmatch(ccd):
        raise ValueError("CCD_IDENTITY_MISMATCH")
    response_id, rows = next(iter(data.items()))
    if (not isinstance(response_id, str) or response_id.upper() != ccd
            or not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)):
        raise ValueError("CCD_IDENTITY_MISMATCH")
    row = rows[0]
    if "chem_comp_id" in row and str(row["chem_comp_id"]).upper() != ccd:
        raise ValueError("CCD_IDENTITY_MISMATCH")
    if row.get("release_status") != "REL":
        raise ValueError("CCD_NOT_RELEASED")
    if "superseded_by" not in row or row["superseded_by"] not in (None, "", []):
        raise ValueError("CCD_SUPERSESSION_NOT_CLEARED")
    key = row.get("inchi_key") or row.get("inchikey")
    sources = []
    for v in row.get("smiles") or []:
        if not isinstance(v, dict) or not isinstance(v.get("name"), str) or not v["name"].strip():
            continue
        if not isinstance(v.get("program"), str) or not v["program"].strip():
            continue
        sources.append({"smiles":v["name"].strip(),"program":v["program"],"version":v.get("version")})
    if not isinstance(key, str) or not KEY.fullmatch(key) or not sources:
        raise ValueError("CCD_IDENTITY_OR_STEREO_UNAVAILABLE")
    return {"ccd":ccd,"full_inchikey":key,"smiles":list(dict.fromkeys(v["smiles"] for v in sources)),
            "smiles_sources":sources,"release_status":"REL","revision_date":row.get("revision_date")}
