import hashlib
import unittest

from skill_agent_phase1_2.backend.m2_visual_documents import _encode, render_visual_documents


class TestDefaultReportLayout(unittest.TestCase):
    def setUp(self):
        self.snapshot={
            "version":"assign.m2.outputs.v1","research_id":"synthetic","runtime_commit":"source",
            "study":{"display_name":"Target <A>","target_accession":"DEMO","species":"Homo sapiens"},
            "runs":[{"id":"r1","pose_id":"p1","poses":[{"pose_id":"p1"}],"ligand_name":"Molecule <one>",
                     "full_inchikey":"key","comparison_protocol":"protocol","sequence_sha256":"sequence",
                     "seed":None,"affinity":{"units":"UNKNOWN","ic50_like_nm":None}}],
            "summaries":[],"results":[],"alignments":[],"molstar":{},"pairs":[]}
        self.key=hashlib.sha256(_encode(self.snapshot)).hexdigest()

    def test_unknown_seed_minimal_default_and_escaped_title(self):
        docs=render_visual_documents(self.snapshot,self.key,[],{},{}.__getitem__)
        self.assertEqual(set(docs),{"en","zh"})
        for lang in docs:
            self.assertEqual(set(docs[lang]),{"archive","summary"})
            for kind,formats in docs[lang].items():
                self.assertEqual(set(formats),{"html","pdf"})
                self.assertTrue(formats["pdf"].startswith(b"%PDF"))
                self.assertIn(b"Target &lt;A&gt;",formats["html"])
                self.assertIn(b"Content-Security-Policy",formats["html"])
            html=docs[lang]["archive"]["html"]
            for chapter in range(1,7):
                self.assertIn(f'href="#E{chapter}"'.encode(),html)
                self.assertIn(f'id="E{chapter}"'.encode(),html)
        self.assertIn("未知 Seed".encode(), docs["zh"]["summary"]["html"])

    def test_stale_snapshot_cannot_export(self):
        self.snapshot["study"]["display_name"]="Modified"
        with self.assertRaisesRegex(ValueError, "Snapshot hash"):
            render_visual_documents(self.snapshot,self.key,[],{},{}.__getitem__)

    def test_wrong_comparison_bytes_cannot_export(self):
        self.snapshot["pairs"]=[{"artifact_hash":"0"*64}]
        key=hashlib.sha256(_encode(self.snapshot)).hexdigest()
        with self.assertRaisesRegex(ValueError,"artifact hash"):
            render_visual_documents(self.snapshot,key,[],{},lambda digest:b"wrong")
