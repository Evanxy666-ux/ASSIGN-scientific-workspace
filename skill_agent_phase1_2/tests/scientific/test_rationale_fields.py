"""Provider-independent checks for bounded, single-line proposal explanations."""
import unittest

from skill_agent_phase1_2.scientific.byok_edit_schema import validate_proposal


class RationaleContract(unittest.TestCase):
    def test_valid_and_rejected_boundaries(self):
        ops = [{"op": "DEL_ATOM", "map_id": 2}, {"op": "STOP"}]
        for value, suffix in [
            (None, "TYPE"), ("  ", "EMPTY"), ("a" * 601, "LENGTH"),
            ("one\ntwo", "CONTROL"), ("one\ttwo", "CONTROL"),
        ]:
            with self.subTest(reason=suffix):
                with self.assertRaisesRegex(ValueError, "^INVALID_PROPOSAL_RATIONALE_" + suffix + "$"):
                    validate_proposal({"operations": ops, "brief_rationale": value})
        for value in ("探索局部变化", "a" * 600):
            self.assertEqual(validate_proposal({"operations": ops, "brief_rationale": value}), ops[:-1])
