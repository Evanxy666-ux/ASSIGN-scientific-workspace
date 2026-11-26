"""Import source-bound historical chemistry into an existing study, without a screening run."""
import base64
import csv
import io
import json
import math
import re

from fastapi import HTTPException

from . import cpu_molecule_library as library
from . import cpu_references, research_management
from .cpu_research import ticket
from .cpu_storage import get_blob, put_blob, sha
from ..scientific.contracts import digest

CONTRACT = "ASSIGN_HISTORICAL_ASSETS_V1"
IMPORT = "M2_HISTORICAL_IMPORT"
CONSTRUCT = "M2_HISTORICAL_CONSTRUCT"
EDGE = "M2_HISTORICAL_EDGE"
ROLE = "M2_HISTORICAL_ROLE"
PROPERTY = "M2_HISTORICAL_PROPERTY"
ROLES = {"PARENT", "DERIVATIVE", "PREDICTED_REFERENCE", "REFERENCE", "CANDIDATE", "UNSCORED"}
ROLE_NAMES = {"ORIGINAL": "PARENT", "PREDICTED_REFERENCE": "REFERENCE"}


def require(condition, detail):
    if not condition:
        raise HTTPException(422, detail)


def token(value):
    require(isinstance(value, str) and 0 < len(value.strip()) <= 160, "HISTORICAL_LABEL_INVALID")
    return value.strip()


def member(files, path):
    require(isinstance(path, str) and path in files, "HISTORICAL_MEMBER_MISSING")
    return files[path]


def json_file(files, path):
    raw = member(files, path)
    require(len(raw) <= 1_000_000, "HISTORICAL_JSON_TOO_LARGE")
    value = json.loads(raw.decode("utf-8-sig"))
    require(isinstance(value, dict), "HISTORICAL_JSON_OBJECT_REQUIRED")
    return value


class SourceRows:
    def __init__(self, files):
        self.files = files
        self.cache = {}

    def get(self, name, column, value):
        if name not in self.cache:
            raw = member(self.files, name)
            require(len(raw) <= 4_000_000, "HISTORICAL_TABLE_TOO_LARGE")
            reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
            fields = reader.fieldnames or []
            require(0 < len(fields) <= 256 and len(set(fields)) == len(fields), "HISTORICAL_TABLE_COLUMNS_INVALID")
            all_rows = []
            for row in reader:
                require(len(all_rows) < 20000 and None not in row and None not in row.values(), "HISTORICAL_TABLE_INVALID")
                all_rows.append(row)
            self.cache[name] = fields, all_rows
        fields, rows = self.cache[name]
        require(column in fields, "HISTORICAL_SOURCE_SELECTOR_INVALID")
        return [row for row in rows if row[column] == value]

    def one(self, name, column, value):
        matched = self.get(name, column, value)
        require(len(matched) == 1, "HISTORICAL_SOURCE_ROW_AMBIGUOUS_OR_MISSING")
        return matched[0]


def construct_record(spec, files, target):
    raw = member(files, spec["fasta"])
    require(len(raw) <= 150000, "HISTORICAL_FASTA_TOO_LARGE")
    lines = raw.decode("ascii").strip().splitlines()
    require(bool(lines) and lines[0].startswith(">") and len(lines) >= 2, "HISTORICAL_FASTA_INVALID")
    sequence = "".join(line.strip().upper() for line in lines[1:])
    require(re.fullmatch("[ACDEFGHIKLMNPQRSTVWYBXZJUO]{1,20000}", sequence), "HISTORICAL_FASTA_INVALID")
    require(target["accession"] in re.findall(r"[A-Za-z0-9-]+", lines[0][1:]), "HISTORICAL_FASTA_TARGET_MISMATCH")
    positions = spec["canonical_positions"]
    require(isinstance(positions, list) and len(positions) == len(sequence), "HISTORICAL_MAPPING_LENGTH_MISMATCH")
    observed = [i for i in positions if i is not None]
    require(observed and all(type(i) is int and i > 0 for i in observed)
            and observed == sorted(set(observed)), "HISTORICAL_CANONICAL_MAPPING_INVALID")
    require(sha(sequence.encode()) == spec["sequence_sha256"], "HISTORICAL_SEQUENCE_HASH_MISMATCH")
    return dict(target, type=token(spec["type"]), sequence=sequence, sequence_sha256=spec["sequence_sha256"],
                fasta_sha256=sha(raw), canonical_positions=positions)


def identity_profiles(entries, files, rows):
    require(isinstance(entries, list) and 1 <= len(entries) <= 24, "HISTORICAL_IDENTITY_COUNT")
    molecules, smiles = [], []
    for entry in entries:
        source_id = token(entry["source_id"])
        role = entry["role"]
        require(role in ROLES, "HISTORICAL_ROLE_INVALID")
        authority = entry["authority"]
        reg = rows.one(authority["file"], authority["id_column"], source_id)
        source_role = reg[authority["role_column"]].upper()
        require(ROLE_NAMES.get(source_role, source_role) == ROLE_NAMES.get(role, role), "HISTORICAL_ROLE_CONFLICT")
        key = reg[authority["key_column"]]
        require(entry["full_inchikey"] == key, "HISTORICAL_AUTHORITY_KEY_CONFLICT")
        raw = member(files, entry["sdf"])
        result = library.worker({"op": "sdf", "encoded": base64.b64encode(raw).decode("ascii")}, 30)["rows"]
        require(len(result) == 1 and not result[0].get("error") and result[0]["smiles"], "HISTORICAL_SDF_IDENTITY_RESTRICTED")
        smiles.append(result[0]["smiles"])
        molecules.append({"source_id": source_id, "label": token(entry["label"]), "role": role, "full_inchikey":key,
                          "sdf_sha256": sha(raw), "registry_sha256": sha(files[authority["file"]]),
                          "authority_parent": reg.get(authority.get("parent_column"))})
    profiles = library.worker({"op": "inspect", "smiles": list(dict.fromkeys(smiles))}, 60)["profiles"]
    for mol, smi in zip(molecules, smiles):
        profile = profiles[smi]
        ident = profile.get("identity") or {}
        require(profile.get("grade") == "A" and ident.get("full_inchikey") == mol["full_inchikey"], "HISTORICAL_FULL_IDENTITY_REQUIRED")
        mol.update(identity_hash=ident["identity_hash"], canonical_isomeric_smiles=ident["canonical_isomeric_smiles"], profile=profile)
    require(len({m["full_inchikey"] for m in molecules}) == len(molecules)
            and len({m["source_id"] for m in molecules}) == len(molecules), "HISTORICAL_DUPLICATE_IDENTITY_OR_SOURCE_ID")
    return molecules


def lineage_records(items, by_name, files, rows):
    require(isinstance(items,list) and len(items) <= 24, "HISTORICAL_LINEAGE_COUNT")
    result = []
    for item in items:
        parent, child = by_name[item["parent"]], by_name[item["child"]]
        require(parent["role"] == "PARENT" and child["role"] == "DERIVATIVE"
                and child["authority_parent"] == parent["source_id"], "HISTORICAL_PARENT_CHILD_MISMATCH")
        source = rows.one(item["source"], item["child_column"], child["source_id"])
        require(source[item["parent_column"]] == parent["source_id"], "HISTORICAL_EDIT_PARENT_CONFLICT")
        edit_file = item["edit_record"]
        edit = json_file(files, edit_file)
        operations = json.loads(source[item["operations_column"]])
        require(isinstance(operations, list) and 0 < len(operations) <= 200
                and source[item["edit_sha_column"]] == sha(files[edit_file]), "HISTORICAL_EDIT_RECEIPT_MISMATCH")
        require(operations in [edit.get("llm_operations"), edit.get("effective_operations"), edit.get("source_metadata_operations")], "HISTORICAL_EDIT_OPERATIONS_CONFLICT")
        require(edit.get("smiles"), "HISTORICAL_EDIT_PRODUCT_MISSING")
        checked = library.worker({"op":"inspect", "smiles":[edit["smiles"]]}, 30)["profiles"][edit["smiles"]]
        require(checked.get("identity",{}).get("full_inchikey") == child["full_inchikey"], "HISTORICAL_EDIT_PRODUCT_CONFLICT")
        result.append({"parent":parent["source_id"],"child":child["source_id"],"parent_inchikey":parent["full_inchikey"],
                       "child_inchikey":child["full_inchikey"],"parent_identity_hash":parent["identity_hash"],
                       "child_identity_hash":child["identity_hash"],"source_sha256":sha(files[item["source"]]),
                       "edit_sha256":sha(files[edit_file]),"operations":operations,"mapped_product_smiles":edit.get("smiles_with_maps")})
        if item.get("atom_map_record"):
            row=json_file(files,item["atom_map_record"])
            require(row.get("id")==child["source_id"] and row.get("parent")==parent["source_id"] and
                    row.get("derivative_mapped")==edit.get("smiles_with_maps") and isinstance(row.get("parent_mapped"),str),
                    "HISTORICAL_EDIT_ATOM_MAP_MISMATCH")
            result[-1]["atom_map"]={"parent_mapped":row["parent_mapped"],"child_mapped":row["derivative_mapped"],
                                    "sha256":sha(files[item["atom_map_record"]])}
    require(len({e["child"] for e in result})==len(result), "HISTORICAL_DERIVATIVE_MULTIPLE_PARENTS")
    require({m["source_id"] for m in by_name.values() if m["role"]=="DERIVATIVE"} == {e["child"] for e in result}, "HISTORICAL_DERIVATIVE_SOURCE_MISSING")
    return result


def property_records(items, by_name, files, rows):
    require(isinstance(items,list) and len(items) <= 100,"HISTORICAL_PROPERTY_COUNT")
    values = []
    for item in items:
        record = {"kind":item.get("type"),"molecule":item.get("molecule"),"status":"PENDING_VERIFICATION"}
        try:
            mol = by_name[item["molecule"]]
            row = rows.one(item["source"],item["id_column"],mol["source_id"])
            record.update(source_sha256=sha(files[item["source"]]),identity_hash=mol["identity_hash"],full_inchikey=mol["full_inchikey"])
            if item["type"] == "ADMET":
                require(row[item["key_column"]] == mol["full_inchikey"], "HISTORICAL_ADMET_IDENTITY_CONFLICT")
                valid = rows.get(item["validity"], "ID", mol["source_id"])
                require(valid, "HISTORICAL_ADMET_ENDPOINTS_MISSING")
                endpoints = []
                for check in valid:
                    endpoint = token(check["Endpoint"])
                    val = float(check["Value"])
                    require(math.isfinite(val) and endpoint in row and math.isclose(float(row[endpoint]), val, rel_tol=1e-9,abs_tol=1e-11), "HISTORICAL_ADMET_VALUE_CONFLICT")
                    endpoints.append({"endpoint":endpoint,"value":val,"unit":check["Units"],"range_status":check["Range_status"],
                                      "applicability":check["Applicability"],"review_use":check["Review_use"],"lineage":check["Model_metrics_lineage"]})
                require(len({v["endpoint"] for v in endpoints}) == len(endpoints),"DUPLICATE_ADMET_ENDPOINT")
                record.update(model=token(row[item["model_column"]]),endpoints=endpoints,validity_sha256=sha(files[item["validity"]]))
            elif item["type"] == "PHYSICOCHEMICAL":
                # An accession-free historical descriptor table must independently agree on molecular formula.
                expected = mol["profile"]["descriptors"].get("Formula")
                require(expected and row.get("Formula")==expected, "HISTORICAL_DESCRIPTOR_FORMULA_CONFLICT")
                record.update(values={k:v for k,v in row.items() if k!=item["id_column"]})
            else:
                raise ValueError("HISTORICAL_PROPERTY_TYPE_UNSUPPORTED")
            record["status"]="HISTORICAL_SOURCE_VERIFIED"
        except (HTTPException, KeyError, ValueError, TypeError) as err:
            record["reason"]=err.detail if isinstance(err,HTTPException) else "HISTORICAL_EVIDENCE_INCOMPLETE"
        values.append(record)
    return values


def parse(files, study):
    manifest = json_file(files,"manifest.json")
    require(manifest.get("schema")==CONTRACT, "HISTORICAL_FORMAT_UNSUPPORTED")
    hashes=manifest["sources"]
    require(isinstance(hashes,dict) and set(hashes)==set(files)-{"manifest.json"} and
            all(sha(files[k])==v for k,v in hashes.items()), "HISTORICAL_SOURCE_INTEGRITY")
    target=manifest["target"]
    require(isinstance(target,dict) and set(target)=={"accession","species"}, "HISTORICAL_TARGET_INVALID")
    require(target["accession"]==study["target_accession"] and
            token(target["species"]).casefold()==str(study.get("species") or "").strip().casefold(),"HISTORICAL_RESEARCH_TARGET_CONFLICT")
    rows=SourceRows(files)
    construct=construct_record(manifest["construct"],files,target)
    molecules=identity_profiles(manifest["molecules"],files,rows)
    names={m["source_id"]:m for m in molecules}
    return {"construct":construct,"molecules":molecules,"lineage":lineage_records(manifest.get("lineage",[]),names,files,rows),
            "evidence":property_records(manifest.get("evidence",[]),names,files,rows),
            "sources":hashes,"source_extractions":manifest.get("source_extractions",{})}


def binding(c,rid):
    result={}
    for item in library.catalog(c,rid).values():
        if item.get("grade") in ("A","C") and item.get("full_inchikey"):
            result.setdefault((item["full_inchikey"],item["smiles"]),item["id"])
    return result


def preview_for(c,rid,files,parsed):
    old=binding(c,rid)
    roles=cpu_references.records(c,rid,ROLE)
    names={name:row["full_inchikey"] for row in roles for name in (row["label"],row["source_id"])}
    parents={e["child_inchikey"]:e["parent_inchikey"] for e in cpu_references.records(c,rid,EDGE)}
    conflicts=[]
    for edge in parsed["lineage"]:
        if parents.get(edge["child_inchikey"],edge["parent_inchikey"]) != edge["parent_inchikey"]:
            conflicts.append({"child":edge["child"],"reason":"HISTORICAL_EXISTING_PARENT_CONFLICT"})
    active_parents={r["identity_hash"] for r in cpu_references.records(c,rid,"CPU_SELECTION") if r.get("identity_hash")}
    molecule_view=[]
    for m in parsed["molecules"]:
        item={k:v for k,v in m.items() if k!="profile"}
        existing=old.get((m["full_inchikey"],m["canonical_isomeric_smiles"]))
        item.update(id=existing,action="REUSE" if existing else "REGISTER")
        if any(names.get(n,m["full_inchikey"]) != m["full_inchikey"] for n in (m["label"],m["source_id"])):
            conflicts.append({"molecule":m["label"],"reason":"HISTORICAL_LABEL_IDENTITY_CONFLICT"})
        if item["role"]=="PARENT":
            item["historical_parent_only"]=True
            item["different_screening_parent_exists"]=bool(active_parents-{item["identity_hash"]})
        molecule_view.append(item)
    package_sha=digest({k:sha(v) for k,v in sorted(files.items())})
    body={"research_id":str(rid),"package_sha256":package_sha,"construct":parsed["construct"],"molecules":molecule_view,
          "lineage":parsed["lineage"],"evidence":parsed["evidence"],"conflicts":conflicts}
    body["preview_sha256"]=digest(body)
    return body


def inspect_package(c,rid,files):
    try:
        return parse(files,research_management.lookup(c,rid))
    except (UnicodeError, ValueError, TypeError, KeyError, csv.Error, IndexError, AttributeError) as err:
        raise HTTPException(422,"HISTORICAL_PACKAGE_SCHEMA_INVALID") from err


def validate(conn,rid,files):
    return preview_for(conn,rid,files,inspect_package(conn,rid,files))


def commit(conn,rid,files,preview):
    research_management.lookup(conn,rid,lock=True)
    parsed=inspect_package(conn,rid,files)
    current=preview_for(conn,rid,files,parsed)
    existing=library.find(conn,rid,IMPORT,current["package_sha256"])
    if existing:
        require(preview.get("research_id")==str(rid) and preview.get("package_sha256")==current["package_sha256"] and
                preview.get("preview_sha256") in {existing["preview_sha256"],current["preview_sha256"]}, "HISTORICAL_PREVIEW_DRIFT")
        return existing
    require(preview.get("preview_sha256")==current["preview_sha256"] and preview.get("research_id")==str(rid), "HISTORICAL_PREVIEW_DRIFT")
    require(not current["conflicts"],"HISTORICAL_EXISTING_REGISTRY_CONFLICT")
    for raw in files.values():
        put_blob(raw)
    construct=ticket(conn,rid,CONSTRUCT,digest(parsed["construct"]),parsed["construct"])[0]
    ids={}
    for profile_row, item in zip(parsed["molecules"],current["molecules"]):
        mid=item["id"]
        if mid is None:
            data={**profile_row["profile"],"source_sha256":item["sdf_sha256"],"original_name":item["label"],
                  "original_smiles":item["canonical_isomeric_smiles"],"source_role":item["role"],"scores":dict(library.EMPTY_SCORES),
                  "screening_version":None,"provenance":"HISTORICAL_USER_IMPORT","authority":None}
            mid=library.save_report_data(conn,rid,library.LIBRARY,digest([CONTRACT,item["identity_hash"]]),data)["id"]
        ids[item["source_id"]]=mid
        role={k:v for k,v in item.items() if k not in {"action","id","different_screening_parent_exists"}}
        role["molecule_id"]=mid
        ticket(conn,rid,ROLE,digest(role),role)
    for e in parsed["lineage"]:
        edge=dict(e,parent_id=ids[e["parent"]],child_id=ids[e["child"]])
        atom_map=edge.pop("atom_map",None)
        record=ticket(conn,rid,EDGE,digest(edge),edge)[0]
        if atom_map:
            att=dict(atom_map,edge_id=record["id"])
            ticket(conn,rid,"M2_HISTORICAL_EDGE_MAP",digest(att),att)
    for item in parsed["evidence"]:
        saved=dict(item,molecule_id=ids.get(item.get("molecule")))
        ticket(conn,rid,PROPERTY,digest(saved),saved)
    return ticket(conn,rid,IMPORT,current["package_sha256"],{"research_id":str(rid),"construct_id":construct["id"],
                  "molecule_ids":ids,"source_sha256":sha(files["manifest.json"]),"sources":parsed["sources"],
                  "source_extractions":parsed["source_extractions"],"package_sha256":current["package_sha256"],
                  "preview_sha256":current["preview_sha256"],"provenance":"HISTORICAL_USER_IMPORT"})[0]


def project(conn,rid):
    research_management.lookup(conn,rid)
    role_records=cpu_references.records(conn,rid,ROLE)
    lineage=cpu_references.records(conn,rid,EDGE)
    maps=cpu_references.records(conn,rid,"M2_HISTORICAL_EDGE_MAP")
    for edge in lineage:
        candidates=[m for m in maps if m["edge_id"]==edge["id"]]
        if len(candidates)==1:
            edge["atom_map"]=candidates[0]
    return {"constructs":cpu_references.records(conn,rid,CONSTRUCT),"lineage":lineage,
            "molecules":[dict(r,role_registration_id=r["id"],id=r["molecule_id"]) for r in role_records],
            "evidence":cpu_references.records(conn,rid,PROPERTY),"imports":cpu_references.records(conn,rid,IMPORT)}


def reference_documents(conn,rid):
    docs=[]
    for r in cpu_references.records(conn,rid,ROLE):
        if r["role"] not in {"PREDICTED_REFERENCE","REFERENCE"}:
            continue
        ref={"id":r["molecule_id"],"name":r["label"],"identity":{"full_inchikey":r["full_inchikey"],
             "identity_hash":r["identity_hash"],"canonical_isomeric_smiles":r["canonical_isomeric_smiles"]},
             "identity_status":"QUALIFIED","identity_grade":"A","roles":[r["role"]],"computable":True,
             "mechanism_status":"MECHANISM_UNRESOLVED","target_mechanism_match":False,"assays":[],
             "response_sha256":r["registry_sha256"],"historical_molecule_id":r["molecule_id"],"structure_status":"NOT_ASSESSED"}
        docs.append({"research_id":str(rid),"job_id":None,"registration_id":r["id"],"artifact_hash":r["registry_sha256"],
                     "objective":None,"objective_version":None,"legacy":False,"historical":True,"method":"HISTORICAL_USER_IMPORT",
                     "references":[ref]})
    return docs
