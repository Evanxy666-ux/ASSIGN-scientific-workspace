"""Regression tests for source scope, model units, trace layers and safe scientific arrays."""
import io
import json
import math
import struct
import unittest
import zipfile

from skill_agent_phase1_2.scientific import m2_prediction_results as reader
from skill_agent_phase1_2.scientific.m2_boltz_yaml import load_sequences
from skill_agent_phase1_2.scientific.m2_d2_results import bound_pdb


def npz(dtype, shape, body):
    header=repr({"descr":dtype,"fortran_order":False,"shape":shape}).encode()+b"\n"
    with io.BytesIO() as buffer:
        with zipfile.ZipFile(buffer,"w",zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("coords.npy",b"\x93NUMPY\x01\0"+struct.pack("<H",len(header))+header+body)
        return buffer.getvalue()


def native_input():
    return b"version: 1\nsequences:\n- protein:\n    id: A\n    sequence: ACDE\n- ligand:\n    id: B\n    smiles: CCO\nproperties:\n- affinity:\n    binder: B\n"


class ResultReaderTests(unittest.TestCase):
    def test_original_units_once_and_unknown_version_raw_only(self):
        a=reader.affinity({"affinity_pred_value":-3.0,"affinity_probability_binary":0.7},"2.2.1")
        self.assertEqual(a["ic50_like_nm"],1.0)
        self.assertAlmostEqual(a["pic50_like"],9)
        self.assertIsNone(reader.affinity({"affinity_pred_value":-3},"unverified")["ic50_like_nm"])
        for invalid in [float("nan"), float("inf"), True, 1.1,-0.01]:
            with self.assertRaises(ValueError):reader.affinity({"affinity_probability_binary":invalid},"2.2.1")

    def test_native_partial_has_no_invented_seed_or_pose(self):
        r=reader.parse_native({"affinity_arbitrary.json":b'{"affinity_pred_value":-0.25}'},{},[4096])[0]
        self.assertEqual(r["poses"],[])
        self.assertIsNone(r["seed"])
        self.assertIsNone(r["full_inchikey"])
        self.assertIsNone(r["affinity"]["ic50_like_nm"])
        self.assertEqual(r["provenance"],"PARTIAL_RUN_PROVENANCE")

    def test_native_declared_version_cannot_qualify_units(self):
        files={'x.yaml':native_input(),'affinity_x.json':b'{"affinity_pred_value":-1}'}
        for assertion in ({'qualified_model_version':'2.2.1'}, {'model_version_evidence':'SOURCE_MANIFEST','model_version':'2.2.1'}):
            row=reader.parse_native(files,assertion,[8192])[0]
            self.assertIsNone(row['affinity']['ic50_like_nm'])
            self.assertEqual(row['affinity']['raw']['affinity_pred_value'],-1)

    def test_yaml_binder_is_bound_and_unsupported_tags_fail(self):
        self.assertEqual(load_sequences(native_input())["ligand_chain"],"B")
        for invalid in [native_input().replace(b"binder: B",b"binder: A"),
                        native_input().replace(b"smiles: CCO",b"smiles: !!python/object something")]:
            with self.assertRaises(ValueError):load_sequences(invalid)

    def test_pkl_huge_shape_nan_and_bad_lengths_rejected(self):
        for dtype,shape,raw in [("|O",(1,),b"xxxx"),("<f4",(2,),struct.pack("<f",0)),
                                ("<f4",(1,),struct.pack("<f",float("nan"))),("<f4",(2**31,),b"")]:
            with self.subTest(dtype=dtype,shape=shape):
                with self.assertRaises(ValueError):reader.read_arrays(npz(dtype,shape,raw),[1024])
        arr=reader.read_arrays(npz("<f4",(1,3),struct.pack("<fff",0,0,4)),[1024])["coords"]
        self.assertEqual(arr[0],(1,3))
        with self.assertRaises(ValueError):reader.read_arrays(npz("<f4",(3,),struct.pack("<fff",0,0,4)),[10])

    def test_seed_summary_only_counts_independently_assigned_seeds(self):
        def row(seed,nm,p="same"):
            return {"seed":seed,"affinity":{"ic50_like_nm":nm},"full_inchikey":"k","sequence_sha256":"s","comparison_protocol":p}
        sums=reader.summarizes([row(17,3),row(29,1),row(43,2),row(None,0),row(17,70,"other")])
        self.assertEqual(sums[0]["median_ic50_like_nm"],2)
        self.assertEqual(sums[0]["valid_seed_count"],3)
        a=reader.summarizes([row(17,3),row(17,5),row(29,1),row(43,None)])[0]
        self.assertEqual(a["ambiguous_seeds"],[17]);self.assertEqual(a["valid_seed_count"],1)
        self.assertEqual(a["missing_registered_seeds"],[43])

    def test_cross_target_record_does_not_qualify_native(self):
        inputs={"x.yaml":native_input(),"affinity_x.json":b'{"affinity_pred_value":1}',
                "jobs.csv":b"job_id,pair_id,uniprot_accession\nx,a,X\n",
                "pair.csv":b"pair_id,uniprot_accession\na,Y\n","seq.csv":b"uniprot_accession\nY\n"}
        context={"job_id":"x","accession":"X","source_records":
                 {s:{"member":m} for s,m in [("job","jobs.csv"),("pair","pair.csv"),("sequence","seq.csv")]}}
        with self.assertRaisesRegex(ValueError,"NATIVE_SOURCE_SCOPE_MISMATCH"):
            reader.parse_native(inputs,context,[1024])

    def test_json_duplicate_and_exp_overflow(self):
        for body in [b'{"field":0,"field":2}', b'{"field":NaN}', b'{"field":1e500}']:
            with self.assertRaises(ValueError):reader.json_doc(body)


if __name__=="__main__":
    unittest.main()

