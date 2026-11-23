"""Exercise the actual installed Open Babel and RDKit representations offline."""
import unittest

try:
    from openbabel import openbabel as ob, pybel
    from rdkit import Chem
    from rdkit.Chem import AllChem
except ImportError:
    ob = None

from skill_agent_phase1_2.scientific.local_plip_worker import heavy_template


@unittest.skipIf(ob is None, "Requires the PLIP environment")
class HydrogenBindingTest(unittest.TestCase):
    def fixture(self, expected):
        molecule = Chem.AddHs(Chem.MolFromSmiles(expected))
        self.assertEqual(AllChem.EmbedMolecule(molecule, randomSeed=17), 0)
        return molecule

    def call(self, molecule, expected):
        text = Chem.MolToMolBlock(molecule)
        original = pybel.readstring('sdf', text).OBMol
        return heavy_template(original, text, expected, ob, Chem)

    def test_interleaved_explicit_h_and_chirality(self):
        smiles = 'C[C@H](O)C(=O)[O-]'
        mol = self.fixture(smiles)
        result = self.call(Chem.RenumberAtoms(mol, list(reversed(range(mol.GetNumAtoms())))), smiles)
        self.assertEqual(result.NumAtoms(), mol.GetNumHeavyAtoms())
        self.assertEqual(result.GetTotalCharge(), -1)

    def test_deuterium_never_silently_collapsed(self):
        mol = self.fixture('CO')
        next(a for a in mol.GetAtoms() if a.GetAtomicNum() == 1).SetIsotope(2)
        with self.assertRaisesRegex(ValueError, 'NONORDINARY'):
            self.call(mol, 'CO')

    def test_mapped_hydrogen_rejected(self):
        mol = self.fixture('CO')
        next(a for a in mol.GetAtoms() if a.GetAtomicNum() == 1).SetAtomMapNum(4)
        with self.assertRaisesRegex(ValueError, 'NONORDINARY'):
            self.call(mol, 'CO')

    def test_other_enantiomer_rejected(self):
        mol = self.fixture('C[C@H](O)Cl')
        with self.assertRaisesRegex(ValueError, 'STEREOCHEMISTRY_DRIFT'):
            self.call(mol, 'C[C@@H](O)Cl')

    def test_mismatched_charge_rejected(self):
        with self.assertRaisesRegex(ValueError, 'STEREOCHEMISTRY_DRIFT'):
            self.call(self.fixture('CC(=O)[O-]'), 'CC(=O)O')

    def test_legacy_heavy_only_template_unchanged(self):
        molecule = Chem.MolFromSmiles('CO')
        text = Chem.MolToMolBlock(molecule)
        original = pybel.readstring('sdf', text).OBMol
        self.assertIs(heavy_template(original, text, 'CO', ob, Chem), original)

if __name__ == '__main__':
    unittest.main()
