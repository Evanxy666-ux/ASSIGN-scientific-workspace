"""Offline structure contracts. No network, production research or paid credentials."""
from copy import deepcopy
import gzip
import json
import unittest

from skill_agent_phase1_2.scientific import public_structure_discovery as pdb
from skill_agent_phase1_2.backend.cpu_public_structures import associations, instance_proof
from skill_agent_phase1_2.scientific.public_structure_identity import REVIEW

KEY="AAAAAAAAAAAAAA-BBBBBBBBBB-C"


class Source:
    def __init__(self):self.requests=[]

    def read(self,bucket,url):
        self.requests.append(url)
        if "query=" not in url and "json=" not in url:raise AssertionError(url)
        return b'{"result_set":[{"identifier":"1TST"}],"total_count":44}',{"source":bucket,"sha256":"A"}

    def json(self,bucket,url):
        self.requests.append(url)
        receptor={"rcsb_polymer_entity_container_identifiers":{"entity_id":"1","auth_asym_ids":["A"],
            "reference_sequence_identifiers":[{"database_name":"UniProt","database_accession":"T00001"}]},
            "rcsb_entity_source_organism":[{"ncbi_scientific_name":"Test organism"}],
            "rcsb_polymer_entity":{"pdbx_description":"synthetic fixture"}}
        return {"data":{"entries":[{"rcsb_id":"1TST","struct":{"title":"Fixture"},
            "exptl":[{"method":"X-RAY DIFFRACTION"}],"rcsb_entry_info":{"resolution_combined":[2.]},
            "polymer_entities":[receptor],"nonpolymer_entities":[{"nonpolymer_comp":{"chem_comp":{"id":"LIG","name":"fixture","formula_weight":32},
            "rcsb_chem_comp_descriptor":{"InChIKey":KEY,"SMILES_stereo":"CO"}}}]}]}},{"source":bucket,"sha256":"B"}


def coordinates():
    return b"""data_1TST
_entry.id 1TST
_struct_ref.id 1
_struct_ref.entity_id 1
_struct_ref.pdbx_db_accession T00001
_struct_ref.db_name UNP
_entity_src_gen.entity_id 1
_entity_src_gen.pdbx_gene_src_scientific_name 'Test organism'
_entity_poly.entity_id 1
_entity_poly.pdbx_seq_one_letter_code_can AC
_struct_ref_seq.ref_id 1
_struct_ref_seq.pdbx_strand_id A
_struct_ref_seq.seq_align_beg 1
_struct_ref_seq.seq_align_end 2
_struct_ref_seq.db_align_beg 5
_struct_ref_seq.db_align_end 6
loop_
_atom_site.group_PDB
_atom_site.id
_atom_site.label_atom_id
_atom_site.type_symbol
_atom_site.label_comp_id
_atom_site.label_asym_id
_atom_site.label_entity_id
_atom_site.label_seq_id
_atom_site.auth_asym_id
_atom_site.auth_seq_id
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.occupancy
ATOM 1 CA C ALA A 1 1 A 20 0 0 0 1
HETATM 2 C1 C LIG C 3 . B 501 2 0 0 1
HETATM 3 O1 O LIG C 3 . B 501 3 0 0 1
HETATM 4 C1 C LIG D 3 . X 505 60 0 0 1
"""


class ComplexContract(unittest.TestCase):
    def setUp(self):
        self.ref={"id":"R1","identity_status":"QUALIFIED","target":{"species":"Test organism","accession":"T00001"},
                  "identity":{"canonical_isomeric_smiles":"CO","full_inchikey":KEY}}
        self.entry=pdb.discover(Source(),"T00001","Test organism",[self.ref])["items"][0]

    def test_real_coordinates_and_mapped_scope(self):
        raw=coordinates();self.assertEqual(pdb.source_bytes(gzip.compress(raw)),raw)
        s=pdb.scope(raw,self.entry,"LIG","A")
        self.assertEqual(s["instance"],("B",501,"","C"))
        self.assertEqual(s["coverage"],[5]);self.assertEqual(s["unobserved_mapped_positions"],[6])
        self.assertEqual(s["nearest"],2);self.assertNotIn(b"505",s["preview"])

    def test_wrong_archive_id_wrong_species_unmapped_ligand(self):
        for raw in [coordinates().replace(b"_entry.id 1TST",b"_entry.id 2TST"),
                    coordinates().replace(b"Test organism",b"Different organism"),
                    coordinates().replace(b"501 2 0 0",b"501 26 0 0").replace(b"501 3 0 0",b"501 27 0 0")]:
            with self.assertRaises(ValueError):pdb.scope(raw,self.entry,"LIG","A")
        self.assertEqual(pdb.discover(Source(),"T00001","Different organism")["items"],[])

    def test_association_requires_both_structure_and_identity(self):
        pose={"id":"p","accession":"T00001","species":"Test organism","ligand_identity":{"status":"QUALIFIED",
              "full_inchikey":KEY,"canonical_isomeric_smiles":"CO","review_version":REVIEW},"pdb_entry":"1TST",
              "ligand_review_version":REVIEW,"receptor_chain":"A",
              "instance":{"ccd":"LIG","auth_chain":"A","label_chain":"C","auth_seq_id":501,"model":1},
              "artifacts":{"coordinates":"a"*64,"ccd":"b"*64,"ccd_descriptor":"c"*64,"instance_graph":"d"*64}}
        pose["instance_evidence_hash"]=instance_proof(pose)
        self.assertEqual(associations(self.ref,[pose])[0]["status"],"EXACT_MATCH")
        altered=deepcopy(self.ref);altered["identity"]["canonical_isomeric_smiles"]="C[O-]"
        self.assertEqual(associations(altered,[pose])[0]["status"],"CONFLICT")
        self.assertEqual(associations(self.ref,[dict(pose,ligand_identity={"status":"HOLD"},ccd_inchikey=KEY)])[0]["status"],"CANDIDATE_MATCH")
        self.assertEqual(associations(self.ref,[dict(pose,accession="DIFFERENT")]),[])
        moved=deepcopy(pose)
        moved["instance"]["auth_seq_id"]=502
        self.assertEqual(associations(self.ref,[moved])[0]["status"],"CANDIDATE_MATCH")
        different=deepcopy(self.ref)
        different["identity"]["full_inchikey"]="Z"*14+KEY[14:]
        link=associations(different,[pose],negatives=True)[0]
        self.assertEqual((link["status"],link["reason"]),("NO_VERIFIED_MATCH","DIFFERENT_CONNECTIVITY"))
        self.assertEqual(associations(different,[pose]),[])


class AlternativeArchive(unittest.TestCase):
    @staticmethod
    def protein():
        return {"primaryAccession":"T00001","organism":{"scientificName":"Test organism"},
                "uniProtKBCrossReferences":[{"database":"PDB","id":"1TST","properties":[
                    {"key":"Method","value":"X-ray"},{"key":"Resolution","value":"2.50 A"},
                    {"key":"Chains","value":"A/B=3-99"}]}]}

    def test_source_failure_discovers_deposited_ligand_from_public_cross_reference(self):
        protein=self.protein()
        class Fallback:
            def __init__(self):self.urls=[]
            def read(self,bucket,url):
                self.urls.append(url)
                raise ValueError("PUBLIC_RESPONSE_UNAVAILABLE:0")
            def json(self,bucket,url):
                self.urls.append(url)
                if bucket=="uniprot":return protein,{"sha256":"source"}
                return {"1tst":[{"molecule_type":"polypeptide(L)","entity_id":1,"in_chains":["A","C"],
                   "molecule_name":["test construct"]},{"molecule_type":"bound","chem_comp_ids":["LIG"],
                   "molecule_name":["test ligand"],"weight":0.3}]},{"sha256":"metadata"}
        service=Fallback()
        result=pdb.discover(service,"T00001","Test organism")
        self.assertEqual(len(service.urls),3)
        row=result["items"][0]
        self.assertEqual(row["entry"],"1TST")
        self.assertEqual(row["receptors"][0]["chains"],["A"])
        self.assertEqual(row["ligands"][0]["ccd"],"LIG")
        self.assertEqual(row["resolution"],[2.50])
        self.assertEqual(row["metadata_receipts"],["source","metadata"])
        self.assertEqual(result["coverage"][0]["not_examined"],0)
        with self.assertRaisesRegex(ValueError,"UNIPROT_TARGET_OR_SPECIES_MISMATCH"):
            pdb.discover(service,"T00001","other species")

    def test_cancellation_and_budget_do_not_switch_sources(self):
        for condition in ("REQUEST_BUDGET_EXHAUSTED","CANCELLED","DISPATCH_UNKNOWN"):
            class NoBudget:
                def read(self,bucket,url):raise ValueError(condition)
                def json(self,bucket,url):raise AssertionError("unexpected external fallback")
            with self.assertRaisesRegex(ValueError,condition):pdb.discover(NoBudget(),"T00001","Test organism")

    def test_metadata_without_stereo_identity_is_not_accepted(self):
        from skill_agent_phase1_2.scientific.public_structure_pdbe import ccd_descriptor
        with self.assertRaisesRegex(ValueError,"CCD_IDENTITY_OR_STEREO_UNAVAILABLE"):
            ccd_descriptor({"LIG":[{"chem_comp_id":"LIG","inchi_key":KEY,"release_status":"REL","superseded_by":None}]}, "LIG")


    def test_pdbe_release_and_descriptor_provenance(self):
        from skill_agent_phase1_2.scientific.public_structure_pdbe import ccd_descriptor
        row={"release_status":"REL","superseded_by":None,"inchi_key":KEY,
             "smiles":[{"program":"tool","version":"1.2","name":"CO"}],"revision_date":"2026-01-01"}
        evidence=ccd_descriptor({"lig":[row]},"LIG")
        self.assertEqual(evidence["smiles_sources"],[{"smiles":"CO","program":"tool","version":"1.2"}])
        self.assertEqual(evidence["full_inchikey"],KEY)
        for doc in ({"LIG":[dict(row,chem_comp_id="DIFF")]},{"OTHER":[row]},{"LIG":[row],"lig":[row]},
                    {"LIG":[row,row]},{"LIG":[dict(row,superseded_by="NEW")]},
                    {"LIG":[dict(row,release_status="OBS")]},{"LIG":[dict(row,smiles=[{"name":"CO"}])]}):
            with self.assertRaises(ValueError):ccd_descriptor(doc,"LIG")


class StructureRouteContracts(unittest.TestCase):
    """Use the real routers with a read-only, study-scoped in-memory repository."""
    def test_control_uses_raw_ccd_not_stored_instance_identity(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from uuid import uuid4
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from skill_agent_phase1_2.backend import cpu_public_structures as module
        from skill_agent_phase1_2.scientific.public_structure_pdbe import ccd_descriptor

        rid, pid = uuid4(), uuid4()
        raw = {"LIG":[{"release_status":"REL","superseded_by":None,"inchi_key":KEY,
                        "smiles":[{"name":"CO","program":"fixture"}]}]}
        descriptor = ccd_descriptor(raw, "LIG")
        blobs = {"raw":json.dumps(raw).encode(),"descriptor":json.dumps(descriptor).encode()}
        pose = {"import_method":pdb.METHOD,"accession":"T00001","species":"Test organism",
                "instance":{"ccd":"LIG"},"artifacts":{"ccd":"raw","ccd_descriptor":"descriptor"},
                "ligand_identity":{"full_inchikey":"UNRELATED"}}
        class Repo:
            @contextmanager
            def transaction(self):
                yield object()
        async def mutate(request, operation):
            return operation(object())
        app=FastAPI()
        app.include_router(module.router(Repo(),mutate))
        endpoint=f"/api/v1/researches/{rid}/cpu/public-structures/{pid}/structural-reference"
        generated={"status":"QUALIFIED","canonical_isomeric_smiles":"CO","full_inchikey":KEY}
        with patch.object(module,"owned",return_value=pose) as owned, patch.object(module,"lookup",return_value={
                "target_accession":"T00001","species":"Test organism"}), patch.object(module,"get_blob",side_effect=blobs.__getitem__), \
             patch.object(module,"ligand_check",return_value=generated) as check, \
             patch.object(module,"ticket",side_effect=lambda c,r,k,h,d:(dict(d,id="control"),True)):
            response=TestClient(app).post(endpoint,json={})
            self.assertEqual(response.status_code,200)
            record=response.json()
            self.assertEqual(record["role"],"STRUCTURAL_AUTHORITY_CONTROL")
            self.assertEqual(record["assays"],[])
            self.assertEqual(record["identity"]["full_inchikey"],KEY)
            self.assertEqual(record["source_pose_id"],str(pid))
            self.assertEqual(owned.call_args.args[1:],(rid,pid,module.POSE))
            check.assert_called_once_with({"operation":"authority","descriptor":descriptor})
            blobs["descriptor"]=b'{}'
            self.assertEqual(TestClient(app).post(endpoint,json={}).status_code,409)
            check.assert_called_once()

    def test_requested_pose_must_belong_to_study_and_entry_id_must_be_uuid(self):
        from contextlib import contextmanager
        from hashlib import sha256
        from unittest.mock import patch
        from uuid import uuid4
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from skill_agent_phase1_2.backend import cpu_pose_evidence, cpu_public_structures

        study, other, pose = uuid4(), uuid4(), uuid4()
        data = coordinates()
        expected = sha256(data).hexdigest()
        class Connection:
            def execute(self, sql, args):
                self.args = args
                return self
            def fetchone(self):
                if self.args == (pose, study, cpu_pose_evidence.POSE):
                    return {"metadata":{"id":str(pose), "artifacts":{"coordinates":expected}}}
                return None
        class ReadOnly:
            @contextmanager
            def transaction(self):
                yield Connection()
        async def no_mutations(*args):
            raise AssertionError("Validation should occur before any mutation")
        app = FastAPI()
        repo = ReadOnly()
        app.include_router(cpu_public_structures.router(repo,no_mutations))
        app.include_router(cpu_pose_evidence.router(repo,no_mutations))
        web = TestClient(app)
        endpoint = f"/api/v1/researches/{study}/cpu"
        response = web.post(endpoint + "/public-structures/1TST/imports",json={"ccd":"LIG","chain":"A"})
        self.assertEqual(response.status_code,422)
        route = f"/poses/{pose}/coordinates"
        with patch.object(cpu_pose_evidence,"get_blob",return_value=data) as read:
            response = web.get(endpoint + route)
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers["X-Content-SHA256"],expected)
            self.assertEqual(response.content,data)
            self.assertEqual(web.get(f"/api/v1/researches/{other}/cpu" + route).status_code,404)
            read.assert_called_once_with(expected)


if __name__=="__main__":unittest.main()
