import io
import unittest
import zipfile
from skill_agent_phase1_2.scientific import m2_contact_methods as science, m2_uploads, geometry_contacts as g
from skill_agent_phase1_2.scientific.m2_external_handoff import pending


def data(name, states):
    fields={"id":name,"molecule_id":name,"pose_id":name,"pose_label":name,"role":"DERIVATIVE","result_sha256":name,
            "provenance":"SYNTHETIC_ENGINEERING_TEST","source_type":"SYNTHETIC","research_id":"study","version_id":None,
            "method":science.DISTANCE,"method_version":"v1","protocol":"v1","scope_contract":science.SCOPE,
            "accession":"test","species":"test","sequence_sha256":"s","mapping_basis":"m","seed":17,"status":"COMPUTED"}
    fields["rows"]=[{"canonical_position":i,"states":{str(t):s for t in g.THRESHOLDS}} for i,s in enumerate(states,1)]
    return fields


class GroupWorkflow(unittest.TestCase):
    def test_pair_and_four_way_scopes_have_different_results(self):
        a=data("a",[g.POS,g.POS,g.NEG]); b=data("b",[g.POS,g.NEG,g.POS])
        c=data("c",[g.UNKNOWN,g.POS,g.NEG]); d=data("d",[g.POS,g.POS,g.NEG])
        single=science.compare_pair(a,b,4.0,{("a","b")})
        self.assertEqual(single["jaccard"],1/3)
        self.assertEqual(single["parent_change"]["ratio"],0.5)
        group=science.group([a,b,c,d],{("a","b")})
        self.assertEqual(len(group["layers"]),4)
        for layer in group["layers"]:
            self.assertEqual(len(layer["pairs"]),6)
            self.assertEqual(layer["common"],[2,3])
            self.assertEqual(layer["pairs"][0]["parent_change"]["ratio"],0)
            self.assertEqual(layer["pairs"][0]["jaccard"],0)
    def test_unknown_or_empty_has_no_numeric_jaccard(self):
        for x,y in ((g.UNKNOWN,g.POS),(g.NEG,g.NEG)):
            result=science.compare_pair(data("a",[x]),data("b",[y]),4.0,{("a","b")})
            self.assertIsNone(result["jaccard"]);self.assertIsNone(result["parent_change"]["ratio"])
    def test_chemical_methods_require_identical_provenance(self):
        a=data("a",[g.POS]);b=data("b",[g.NEG]);b["seed"]=29
        with self.assertRaisesRegex(ValueError,"PROTOCOL_OR_SCOPE"):science.compare_pair(a,b,4.0,set())
    def test_invalid_archive_names_are_rejected(self):
        f=io.BytesIO()
        with zipfile.ZipFile(f,'w') as archive:archive.writestr('../payload.json','{}')
        with self.assertRaisesRegex(ValueError,'INVALID_MEMBER_PATH'):
            m2_uploads.validate_inputs([('example.zip',f.getvalue())])
    def test_handoff_cannot_imply_remote_execution(self):
        manifest=dict(protocol="STANDARD",research_id="r",molecule={},construct={},guidance={},seed=17,member_hashes={},qualification="TEST",limits=[])
        row=pending("r","p","test",manifest)
        self.assertEqual(row["state"],"AWAITING_EXTERNAL_RESULT");self.assertIsNone(row["authorization"])
        with self.assertRaises(ValueError):pending("different","p","test",manifest)
