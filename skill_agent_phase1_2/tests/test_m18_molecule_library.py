"""Scientific regression fixtures. No discovery network or operational inputs."""
import base64
import unittest

from rdkit import Chem
from skill_agent_phase1_2.scientific import molecule_library as library


class IdentityTests(unittest.TestCase):
    def test_grades_and_preserved_representation(self):
        values=["CCO","OCC","CC(F)Cl","FC=CCl","N[C@@](Br)(I)C(F)Cl","bad?"]
        results=library.dispatch({"op":"inspect","smiles":values})["profiles"]
        self.assertEqual([results[v]["grade"] for v in values],["A","A","B","B","B","E"])
        self.assertEqual(results["CCO"]["identity"]["identity_hash"],results["OCC"]["identity"]["identity_hash"])
        self.assertEqual(results["FC=CCl"]["identity"]["unspecified_stereo"][0]["type"],"Bond_Double")
        self.assertEqual(len(results["CC(F)Cl"]["descriptors"]),11)

    def test_same_complete_source_and_existing_stereo_required(self):
        source="N[C@@](Br)(I)C(F)Cl"
        valid="N[C@@](Br)(I)[C@H](F)Cl"
        key=lambda value:Chem.MolToInchiKey(Chem.MolFromSmiles(value))
        result=library.recover(source,valid,key(valid))
        self.assertEqual(result["grade"],"C")
        self.assertEqual(result["score_link_status"],"NO_VERIFIED_SCORED_IDENTITY")
        for changed in ("N[C@](Br)(I)[C@H](F)Cl",valid+".[Na+]","[15NH2][C@@](Br)(I)[C@H](F)Cl"):
            with self.assertRaisesRegex(ValueError,"RECOVERY_"):
                library.recover(source,changed,key(changed))
        with self.assertRaisesRegex(ValueError,"AUTHORITY_IDENTITY_MISMATCH"):
            library.recover(source,valid,"BAD")

    def test_multirecord_sdf_tracks_unresolved_and_rejected_rows(self):
        blocks=[]
        for name,smiles in [("a","CCO"),("b","CC(F)Cl")]:
            mol=Chem.MolFromSmiles(smiles)
            mol.SetProp("_Name",name)
            blocks.append(Chem.MolToMolBlock(mol))
        raw=("$$$$\n".join(blocks)+"$$$$\n").encode()
        rows=library.sdf_rows(raw)
        self.assertEqual([r["mol_id"] for r in rows],["a","b"])
        self.assertEqual(library.qualified_mol(rows[1]["smiles"])[1],"B")
        with self.assertRaisesRegex(ValueError,"BOUNDARIES"):
            library.sdf_rows(raw[:-5])

    def test_chiral_and_connectivity_contracts(self):
        molecules={k:{"smiles":s} for k,s in [("left","C[C@H](F)Cl"),("right","C[C@@H](F)Cl"),("partial","CC(F)Cl")]}
        job={"op":"compare","molecules":molecules,"pairs":[["stereo","left","right"],["partial","left","partial"]]}
        chiral=library.dispatch({**job,"method":library.STRICT})["results"]
        self.assertLess(chiral["stereo"]["similarity"],1)
        self.assertEqual(chiral["partial"]["error"],"FULL_STEREO_REQUIRED")
        plain=library.dispatch({**job,"method":library.CONNECTIVITY})["results"]
        self.assertEqual(plain["stereo"]["similarity"],1)
        self.assertEqual(plain["partial"]["similarity"],1)
        self.assertEqual(len(plain["partial"]["properties"]),11)


if __name__=="__main__":
    unittest.main()
