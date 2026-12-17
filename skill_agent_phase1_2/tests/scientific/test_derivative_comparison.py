"""Regression tests for the public mapped comparison contract using synthetic inputs."""
import base64
import copy
import unittest
from xml.etree import ElementTree as ET

from rdkit import Chem

from skill_agent_phase1_2.scientific import byok_chemistry
from skill_agent_phase1_2.scientific.derivative_comparison import compare


def request(smiles, *operations):
    proposal = {"operations": [*operations, {"op": "STOP"}], "brief_rationale": "Synthetic test fixture."}
    frozen = byok_chemistry.edit({"smiles": smiles, "proposal": proposal})
    return {"smiles": smiles, "proposal": proposal, "frozen": frozen}


class DerivativeComparisonTest(unittest.TestCase):
    def test_graph_change_and_source_atom_order(self):
        req = request("OCC", {"op": "DEL_ATOM", "map_id": 1})
        result = compare(req)
        self.assertEqual([(a["map_id"], a["kind"]) for a in result["edits"]["atoms"]],
                         [(1, "DELETED"), (2, "NEIGHBOR")])
        self.assertEqual(result["edits"]["bonds"][0]["kind"], "DELETED")
        self.assertEqual(len(result["properties"]), 11)
        self.assertLessEqual(result["alignment"]["max_pixel_error"], 0.5)
        for descriptor in result["properties"][1:]:
            self.assertEqual(descriptor["delta"], descriptor["derivative"] - descriptor["parent"])
        with self.assertRaisesRegex(ValueError, "PARENT_MAPPING_CHANGED"):
            compare({**req, "smiles": "CCO"})

    def test_chiral_export_and_versioned_evidence(self):
        req = request("CC[C@H](F)CCl", {"op": "MUTATE_ATOM", "map_id": 1, "element": "N"})
        identity = req["frozen"]["child"]["identity"]
        block = compare({**req, "export": "derivative.sdf"})["text"]
        mol = Chem.MolFromMolBlock(block)
        self.assertFalse(mol.GetConformer().Is3D())
        self.assertEqual(Chem.MolToInchiKey(mol), identity["full_inchikey"])
        exported = compare({**req, "export": "comparison.svg"})
        self.assertTrue(ET.fromstring(base64.b64decode(exported["base64"])).tag.endswith("svg"))
        altered = copy.deepcopy(req)
        altered["frozen"]["child"]["descriptors"]["QED"] += 0.01
        with self.assertRaisesRegex(ValueError, "FROZEN_DESCRIPTOR_MISMATCH"):
            compare(altered)
        altered = copy.deepcopy(req)
        altered["frozen"]["atom_mapping"][0]["child_index"] += 1
        with self.assertRaisesRegex(ValueError, "FROZEN_EDIT_MISMATCH"):
            compare(altered)

    def test_added_atom_and_bond_changes(self):
        req = request("CCO", {"op": "ADD_ATOM", "map_id": 10000, "element": "C"},
                      {"op": "ADD_BOND", "map_a": 3, "map_b": 10000, "order": "SINGLE"})
        added = compare(req)
        self.assertEqual(set(a["kind"] for a in added["edits"]["atoms"]), {"NEIGHBOR", "ADDED"})
        self.assertEqual(added["edits"]["bonds"][0]["kind"], "ADDED")
        req = request("CCO", {"op": "CHANGE_BOND", "map_a": 2, "map_b": 3, "order": "DOUBLE"})
        changed = compare(req)
        self.assertTrue(all(a["kind"] == "NEIGHBOR" for a in changed["edits"]["atoms"]))
        self.assertEqual(changed["edits"]["bonds"][0]["kind"], "MODIFIED")
