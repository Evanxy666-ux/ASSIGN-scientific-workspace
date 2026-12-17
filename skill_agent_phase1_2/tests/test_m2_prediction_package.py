import hashlib
import io
import json
import unittest
from zipfile import ZipFile

from skill_agent_phase1_2.backend.m2_packages import Package
from skill_agent_phase1_2.scientific import m2_prediction_package as p


class PredictionPackages(unittest.TestCase):
    def setUp(self):
        self.s={"id":"study","target_accession":"TEST","species":"test species"}
        self.m={"id":"m","grade":"A","full_inchikey":"LFQSCWFLJHTTHZ-UHFFFAOYSA-N","identity_hash":"source",
                "role":"UNSCORED","smiles":"CCO","heavy_atoms":3}
        self.c={"accession":"TEST","species":"test species","sequence":"AGS","sequence_sha256":p.fingerprint(b"AGS"),
                "canonical_positions":[5,None,20],"type":"experimental construct"}
        self.cfg=Package(molecule_id="m").model_dump(exclude={"construct_id","custom_construct","msa_data","template_data","molecule_id"})

    def make(self,**extra):
        raw,m=p.compile_input(self.s,self.m,self.c,self.cfg,**extra)
        with ZipFile(io.BytesIO(raw)) as z:
            for name,sha in m["member_hashes"].items():
                self.assertEqual(sha,hashlib.sha256(z.read(name)).hexdigest())
            return json.loads(z.read("input.yaml")),json.loads(z.read("run_manifest.json")),m

    def test_native_contract(self):
        schema,run,m=self.make(msa=b"key,sequence\n-1,AGS\n1,A-S\n")
        self.assertEqual(schema["properties"],[{"affinity":{"binder":"B"}}])
        self.assertEqual(schema["sequences"][0]["protein"]["msa"],"msa.csv")
        self.assertIn("--seed",run["native_cli"])
        self.assertEqual(m["qualification"],"NATIVE_INPUT_VALIDATED")
        self.assertEqual(m["gpu_execution"],"NOT_TESTED_M3")
        with self.assertRaisesRegex(ValueError,"MSA_QUERY"):
            self.make(msa=b">t\nAAA\n")

    def test_local_pocket_and_restricted_input(self):
        self.cfg.update(guidance="POCKET",canonical_contacts=[20])
        schema,_,m=self.make()
        self.assertEqual(schema["constraints"][0]["pocket"]["contacts"],[["A",3]])
        self.cfg["canonical_contacts"]=[6]
        with self.assertRaisesRegex(ValueError,"POSITION_UNAVAILABLE"):
            self.make()
        self.m["grade"]="B"
        with self.assertRaisesRegex(ValueError,"LIGAND_AFFINITY"):
            self.make()

    def test_template_chain_sequence_and_cif(self):
        cif=b"""data_test
_entity_poly.entity_id 1
_entity_poly.type 'polypeptide(L)'
_entity_poly.pdbx_seq_one_letter_code_can AGS
_struct_asym.id C
_struct_asym.entity_id 1
loop_
_atom_site.label_asym_id
_atom_site.group_PDB
_atom_site.label_atom_id
_atom_site.label_seq_id
_atom_site.label_comp_id
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
C ATOM CA 1 ALA 0 0 0
C ATOM CA 2 GLY 1 0 0
C ATOM CA 3 SER 1 1 0
"""
        self.cfg.update(guidance="TEMPLATE",template_chain="C")
        schema,_,_=self.make(template=cif)
        self.assertEqual(schema["templates"][0]["template_id"],"C")
        with self.assertRaisesRegex(ValueError,"SEQUENCE_MISMATCH"):
            self.make(template=cif.replace(b" AGS",b" AGG"))

    def test_d2_and_reconstructed_provenance(self):
        self.cfg.update(protocol="D2",affinity_samples=5,potentials=True,mw_correction=True)
        _,r,m=self.make()
        self.assertEqual(m["qualification"],"DEPENDENCY_REQUIRED")
        self.assertIsNone(r["native_cli"])
        self.cfg.update(protocol="RECONSTRUCTED")
        with self.assertRaisesRegex(ValueError,"HISTORICAL_SOURCE"):
            self.make()
        self.m["historical_source"]={"registry_sha256":"abc"}
        _,r,m=self.make()
        self.assertEqual(m["qualification"],"RECONSTRUCTED_INPUT")

    def test_processed_msa_requires_all_three_matching_arrays(self):
        import struct
        from skill_agent_phase1_2.scientific import m2_d2_msa as msa
        raw=b"key,sequence\n-1,AGS\n"
        source={"sequences":struct.pack("<hiiiii",0,-1,0,3,0,0),"deletions":b"",
                "residues":bytes(msa.TOKEN_IDS[c] for c in "AGS")}
        archive=io.BytesIO()
        with ZipFile(archive,"w") as z:
            for key,data in source.items():
                header=repr({"descr":msa.DESCRIPTORS[key],"fortran_order":False,"shape":(len(data)//struct.calcsize(msa.FORMATS[key]),)}).encode()
                z.writestr(key+".npy",b"\x93NUMPY\x01\x00"+len(header).to_bytes(2,"little")+header+data)
        receipt=msa.verify(raw,archive.getvalue(),"AGS")
        self.assertEqual((receipt["matched_rows"],receipt["matched_residues"]),(1,3))
        with self.assertRaisesRegex(ValueError,"CONTENT_CONFLICT"):
            msa.verify(raw.replace(b"AGS",b"AGT"),archive.getvalue(),"AGT")
        with self.assertRaisesRegex(ValueError,"QUERY_MISMATCH"):
            msa.verify(raw,archive.getvalue(),"AGT")

    def test_portable_assembler_rejects_export_path_escape(self):
        from skill_agent_phase1_2.scientific.m2_d2_package_check import member
        from pathlib import Path
        with self.assertRaisesRegex(ValueError,"INVALID_RELATIVE_PATH"):
            member(Path.cwd(),"../molecule.sdf")
