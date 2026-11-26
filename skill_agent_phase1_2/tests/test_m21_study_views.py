"""Read-only display contracts for M2.1 study counts and prediction evidence."""
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from skill_agent_phase1_2.backend import m2_alignment, m21_study_views as views


class StudyViews(unittest.TestCase):
    def test_aliases_preserve_exact_and_unresolved_identities(self):
        def entry(ref, grade, key, smiles, selection=None):
            return dict(id=ref, grade=grade, full_inchikey=key, smiles=smiles,
                        role="USER_PROVIDED", name=key, selection_key=selection)
        entries = [entry("a", "A", "key1", "s1"), entry("a2", "A", "key1", "s1"),
                   entry("stereo", "A", "key2", "s2"), entry("b", "B", None, "u1", "row1"),
                   entry("b2", "B", None, "u1", "row1")]
        result = views.identities(entries, [{"id": "a2", "label": "Previous parent", "role": "PARENT"}])
        self.assertEqual(len(result), 3)
        self.assertEqual(sum(m["eligible"] for m in result), 2)
        parent = next(m for m in result if m["id"] == "a2")
        self.assertEqual(parent["name"], "Previous parent")
        self.assertEqual(parent["aliases"], ["a", "a2"])
        self.assertFalse(next(m for m in result if m["grade"] == "B")["eligible"])

    def test_native_confidence_requires_same_bound_pose_and_sample(self):
        row = dict(adapter="BOLTZ_NATIVE_V1", version_evidence="SOURCE_RUNTIME_RECEIPT",
                   confidence_scope="STRUCTURE_STAGE_SAMPLE", pose_id="p", affinity={"raw": {}},
                   confidence={"0": {"iptm": 0.85}, "1": {"iptm": 0.32}},
                   poses=[dict(pose_id="other", layer="STRUCTURE_STAGE", sample_index=0),
                          dict(pose_id="p", layer="STRUCTURE_STAGE", sample_index=1)])
        self.assertEqual(views.run_card(row)["iptm"], 0.32)
        self.assertIsNone(views.run_card(dict(row, pose_id="missing"))["iptm"])
        self.assertIsNone(views.run_card(dict(row, poses=row["poses"] * 2))["iptm"])

    def test_saved_snapshot_must_belong_to_current_research(self):
        with patch.object(views, "lookup"), patch.object(views, "records", return_value=[]), \
             patch.object(views, "owned", return_value={"snapshot_sha256": "a"}) as owned, \
             patch.object(views, "get_blob", return_value=b'{"research_id":"different"}'):
            with self.assertRaises(HTTPException) as error:
                views.optimization(None, "research", "selected")
        self.assertEqual(error.exception.status_code, 409)
        owned.assert_called_once_with(None, "research", "selected", "M2_OUTPUT_SNAPSHOT")

    def test_historical_parent_role_never_creates_screening_selection(self):
        c = Mock()
        c.execute.return_value = [{"kind": views.history.IMPORT, "n": 1}]
        role = {"id":"role", "molecule_id":"m", "label":"P", "role":"PARENT"}
        row = {"id":"m", "name":"m", "role":"USER_PROVIDED", "grade":"A", "full_inchikey":"k", "smiles":"s"}
        docs = {views.history.ROLE: [role], "CPU_DISCOVERY_REPORT":
                [{"id":"zh", "snapshot_sha256":"a"}, {"id":"en", "snapshot_sha256":"a"}]}
        with patch.object(views, "lookup"), patch.object(views, "records", side_effect=lambda c,r,k:docs.get(k, [])), \
             patch.object(views.library, "catalog", return_value={"m":row}), \
             patch.object(views.predictions, "project", return_value={"runs":[], "summaries":[]}):
            result = views.overview(c, "research")
        self.assertEqual(result["counts"]["historical_roles"], 1)
        self.assertEqual(result["counts"]["selections"], 0)
        self.assertEqual(result["counts"]["screenings"], 0)
        self.assertEqual(result["counts"]["reports"], 1)
        self.assertEqual(result["counts"]["molecules"], 1)
        self.assertEqual(result["counts"]["runs"], 0)

    def test_domain_projection_requires_matching_saved_frame_and_mapping(self):
        valid = {"frame_id":"g", "requested_region":"DOMAIN", "fitted_region":"GLOBAL", "new_fits":0,
                 "method_version":"r1", "mapping_hashes":{"a":"hash"}}
        frame = {"id":"g", "mode":"GLOBAL", "method_version":"r1", "mapping_evidence":{"a":"hash"}}
        for receipt, expected in ((valid, True), (dict(valid, mapping_hashes={"a":"other"}), False),
                                  (dict(valid, frame_id="other"), False), (dict(valid, method_version="r2"), False)):
            with patch.object(m2_alignment, "snapshots", return_value=[dict(frame)]), \
                 patch.object(m2_alignment, "records", return_value=[receipt]):
                actual = m2_alignment.display_frames(None, "research")[0]
            self.assertEqual(bool(actual.get("domain_equivalence")), expected)
