"""Local SD import must preserve stereochemistry while retaining the submitted bytes."""
import hashlib
import unittest

from rdkit import Chem
from rdkit.Chem import rdDepictor
from skill_agent_phase1_2.scientific.sdf_import import read_records


class InputStereo(unittest.TestCase):
    def test_enantiomers_remain_distinct_and_mapped_source_is_byte_bound(self):
        blocks = []
        expected = []
        for smiles in ('F[C@](Cl)(Br)I','F[C@@](Cl)(Br)I'):
            mol = Chem.MolFromSmiles(smiles)
            expected.append(Chem.MolToInchiKey(mol))
            mol.GetAtomWithIdx(1).SetAtomMapNum(42)
            rdDepictor.Compute2DCoords(mol)
            blocks.append(Chem.MolToMolBlock(mol) + '$$$$\n')
        raw=''.join(blocks).encode('ascii')
        signed=read_records(raw)
        self.assertEqual(signed['sha256'],hashlib.sha256(raw).hexdigest())
        self.assertNotEqual(expected[0],expected[1])
        self.assertEqual([r['full_inchikey_as_parsed'] for r in signed['rows']],expected)
        self.assertTrue(all(':42' not in r['smiles'] for r in signed['rows']))

    def test_ambiguous_enhanced_stereo_requires_review(self):
        mol=Chem.MolFromSmiles('F[C@H](Cl)[C@H](F)Cl |o1:1,3|')
        block=Chem.MolToMolBlock(mol,forceV3000=True)
        with self.assertRaisesRegex(ValueError,'STEREO_OR_QUERY'):
            read_records((block+'$$$$\n').encode('ascii'))
