"""Offline structure contracts. No network, production research or paid credentials."""
from copy import deepcopy
import gzip
import json
import unittest

from skill_agent_phase1_2.scientific import public_structure_discovery as pdb
from skill_agent_phase1_2.backend.cpu_public_structures import associations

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
        self.ref={"id":"R1","target":{"species":"Test organism","accession":"T00001"},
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
              "full_inchikey":KEY,"canonical_isomeric_smiles":"CO"},"pdb_entry":"1TST","instance":{},"artifacts":{}}
        self.assertEqual(associations(self.ref,[pose])[0]["status"],"EXACT_MATCH")
        altered=deepcopy(self.ref);altered["identity"]["canonical_isomeric_smiles"]="C[O-]"
        self.assertEqual(associations(altered,[pose])[0]["status"],"CONFLICT")
        self.assertEqual(associations(self.ref,[dict(pose,ligand_identity={"status":"HOLD"},ccd_inchikey=KEY)])[0]["status"],"CANDIDATE_MATCH")
        self.assertEqual(associations(self.ref,[dict(pose,accession="DIFFERENT")]),[])


if __name__=="__main__":unittest.main()
