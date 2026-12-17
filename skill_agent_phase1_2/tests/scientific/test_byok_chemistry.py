"""Public synthetic fixtures for local proposal validation. Never contact a provider."""
import json
import unittest

from skill_agent_phase1_2.scientific.byok_edit_schema import parse_candidates, strict_tool
from skill_agent_phase1_2.scientific.m1_chemistry import dispatch


def atom(op, map_id, **kwargs):
    return {"op": op, "map_id": map_id, **kwargs}


def bond(op, a, b, **kwargs):
    return {"op": op, "map_a": a, "map_b": b, **kwargs}


def proposal(*operations):
    return {"operations": [*operations, {"op": "STOP"}], "brief_rationale": "Synthetic local test."}


def run_edit(smiles, *ops, **extra):
    return dispatch({"op": "byok_edit", "smiles": smiles, "proposal": proposal(*ops), **extra})


class ByokChemistryTest(unittest.TestCase):
    def test_single_and_multiple_wire_contracts(self):
        p = proposal(atom("DEL_ATOM", 3))
        for count in (1, 2, 3):
            schema = strict_tool(count)["function"]
            self.assertTrue(schema["strict"])
            self.assertFalse(schema["parameters"]["additionalProperties"])
            envelope = p if count == 1 else {"candidates": [p] * count}
            self.assertEqual(parse_candidates(json.dumps(envelope), count), [p] * count)
        with self.assertRaisesRegex(ValueError, "COUNT"):
            parse_candidates(json.dumps({"candidates": [p]}), 2)
        for text in ['{"candidates":[],"candidates":[]}', '{"a":NaN}', '{bad']:
            with self.assertRaises(ValueError):
                parse_candidates(text)
        for count in (0, True, 4):
            with self.assertRaises(ValueError):
                strict_tool(count)

    def test_chemistry_is_not_limited_to_three_terminal_rules(self):
        p = run_edit("CCO", atom("ADD_ATOM", 10000, element="C"), bond("ADD_BOND", 3, 10000, order="SINGLE"))
        self.assertEqual(p["child"]["identity"]["canonical_isomeric_smiles"], "CCOC")
        self.assertEqual(len(p["atom_mapping"]), 3)
        added = next(a for a in p["changed_atoms"] if a["map_id"] == 10000)
        self.assertIsNone(added["parent_index"])
        self.assertIsNotNone(added["child_index"])
        self.assertEqual(p["changed_bonds"], [{"maps":[3,10000],"before":None,"after":"SINGLE"}])
        self.assertIn("<svg", p["child"]["highlighted_svg"])
        self.assertIn("<svg", p["parent"]["highlighted_svg"])
        self.assertFalse(p["new_affinity_prediction"])
        p = run_edit("CCO", bond("CHANGE_BOND", 2, 3, order="DOUBLE"))
        self.assertEqual(p["child"]["identity"]["canonical_isomeric_smiles"], "CC=O")
        p = run_edit("CCO", atom("MUTATE_ATOM", 3, element="N"))
        self.assertEqual(p["child"]["identity"]["canonical_isomeric_smiles"], "CCN")

    def test_distinguishes_goal_from_qc_and_efficacy(self):
        p = run_edit("CCO", atom("DEL_ATOM", 3), objective="降低分子量")
        self.assertEqual(p["goal_status"], "DESCRIPTOR_GOAL_MET")
        p = run_edit("CCF", atom("MUTATE_ATOM", 3, element="Cl"), objective="Lower MW")
        self.assertEqual(p["status"], "PASS")
        self.assertEqual(p["goal_status"], "DESCRIPTOR_GOAL_NOT_MET")
        p = run_edit("CCO", atom("MUTATE_ATOM", 3, element="F"), objective="Improve binding")
        self.assertEqual(p["goal_status"], "DESIGN_HYPOTHESIS_NOT_VALIDATED")
        self.assertIsNone(p["predicted_ic50_like"])
        p = run_edit("CCO", atom("MUTATE_ATOM", 3, element="F"), objective_kind="LOWER_CLOGP")
        g = p["objective_qualification"]
        self.assertEqual(g["descriptor"], "cLogP")
        self.assertAlmostEqual(g["delta"], g["child_value"] - g["parent_value"])

    def test_scope_and_novelty(self):
        with self.assertRaisesRegex(ValueError, "PARENT_MAPPING_CHANGED"):
            run_edit("CCO", atom("DEL_ATOM", 3), expected_map_sha256="stale")
        with self.assertRaisesRegex(ValueError, "OUTSIDE_EDIT_REGION"):
            run_edit("CCO", atom("DEL_ATOM", 3), allowed_map_ids=[1])
        with self.assertRaisesRegex(ValueError, "NO_NEW_IDENTITY"):
            run_edit("CCC", atom("DEL_ATOM", 1), atom("ADD_ATOM", 10000, element="C"),
                     bond("ADD_BOND", 3, 10000, order="SINGLE"))
        for op in (atom("DEL_ATOM", True), atom("DEL_ATOM", -1), atom("MUTATE_ATOM", 3, element="Au"),
                   atom("SET_CHIRAL", 2, chirality="CCW")):
            with self.assertRaises(ValueError):
                run_edit("CCO", op)

    def test_unchanged_stereochemistry_roundtrip(self):
        for smiles in ("CC[C@H](F)CCl", "CC/C=C/CCCl"):
            p = run_edit(smiles, atom("MUTATE_ATOM", 1, element="N"))
            self.assertEqual(p["stereo"]["status"], "PRESERVED")
        for smiles in ("CC(F)CCl", "CC=CCCl"):
            with self.assertRaisesRegex(ValueError, "UNDEFINED_STEREO"):
                run_edit(smiles, atom("MUTATE_ATOM", 1, element="N"))
        with self.assertRaisesRegex(ValueError, "OUTSIDE_EDIT_REGION"):
            run_edit("C[C@H](F)CO", atom("MUTATE_ATOM", 3, element="Cl"))

    def test_fragments_valence_and_region_bridging(self):
        with self.assertRaisesRegex(ValueError, "FRAGMENT"):
            run_edit("CCO", bond("DEL_BOND", 1, 2))
        with self.assertRaisesRegex(ValueError, "VALENCE"):
            run_edit("CCF", bond("CHANGE_BOND", 2, 3, order="TRIPLE"))
        with self.assertRaisesRegex(ValueError, "CROSS_REGION|ONE_EDIT_REGION"):
            run_edit("Cc1ccccc1C", atom("ADD_ATOM", 10000, element="C"),
                     bond("ADD_BOND", 1, 10000, order="SINGLE"), bond("ADD_BOND", 10000, 8, order="SINGLE"))
        with self.assertRaisesRegex(ValueError, "OUTSIDE_EDIT_REGION"):
            run_edit("Cc1ccccc1C", atom("DEL_ATOM", 2))
        with self.assertRaisesRegex(ValueError, "MAX_TWO_EDIT_REGIONS"):
            run_edit("Cc1c(C)c(C)ccc1", atom("DEL_ATOM", 1), atom("DEL_ATOM", 4), atom("DEL_ATOM", 6))

    def test_no_key_deterministic_edit_regression(self):
        for s, rule in (("CCF", "TERMINAL_F_TO_CL"), ("CCCl", "TERMINAL_CL_TO_F"), ("CCO", "ALCOHOL_OH_TO_F")):
            result = dispatch({"op": "edit", "smiles": s, "origin":"RULE", "atom_index":2, "rule":rule})
            self.assertEqual(result["status"], "PASS")
            self.assertEqual(result["origin"], "RULE")


if __name__ == "__main__":
    unittest.main()

