import copy
import hashlib
import json
from pathlib import Path
import unittest

from fastapi import HTTPException
from skill_agent_phase1_2.backend.cpu_admet import extract


SOURCE = Path(__file__).resolve().parents[3] / "examples" / "admet_demo_simulated.json"
ETHANOL = {"mol_id":"DEMO-ETHANOL", "identity_hash":"e"*64,
           "identity":{"full_inchikey":"LFQSCWFLJHTTHZ-UHFFFAOYSA-N","canonical_isomeric_smiles":"CCO"}}


class ExistingADMETReader(unittest.TestCase):
    def setUp(self):
        self.raw = SOURCE.read_bytes()
        self.doc = json.loads(self.raw)

    def test_read_simulation(self):
        out = extract(self.raw, [ETHANOL], ETHANOL)
        self.assertEqual(out["provenance"], "SIMULATED")
        self.assertEqual(out["source_sha256"], hashlib.sha256(self.raw).hexdigest())
        self.assertEqual(out["weights_sha256"], self.doc["provenance"]["checkpoint_hashes"])
        self.assertFalse(out["local_inference"])
        self.assertEqual(out["applicability"], "NOT_ESTABLISHED")

    def test_historical_receipt_remains_replayed(self):
        # Exercise the historical wire contract in memory using synthetic data.
        self.doc.pop("execution_provenance")
        self.doc["new_local_model_inference"] = True
        out = extract(json.dumps(self.doc).encode(), [ETHANOL], ETHANOL)
        self.assertEqual(out["provenance"], "REPLAYED")
        self.assertFalse(out["eligible_for_efficacy_or_safety_claim"])
        self.assertEqual(out["source_attestation"], "USER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED")

    def test_reject_wrong_molecule_or_extra_unowned_data(self):
        for path, value in (("full_inchikey", "WRONG"), ("canonical_isomeric_smiles","CCC")):
            doc = copy.deepcopy(self.doc)
            doc["records"].append({**doc["records"][0], path:value})
            with self.assertRaises(HTTPException) as error:
                extract(json.dumps(doc).encode(), [ETHANOL], ETHANOL)
            self.assertEqual(error.exception.detail, "ADMET_IDENTITY_OUTSIDE_SCREENING")

    def test_wrong_unit_model_weights_or_origin_are_rejected(self):
        for selector, key, bad in ((("records",0,"endpoints","BBB_Martins"),"units","nM"),
                                   (("provenance",),"checkpoint_hashes",["0"*64]*10),
                                   (("provenance","versions"),"admet-ai","unknown"),
                                   ((),"execution_provenance","LOCAL_SUCCESS")):
            doc = copy.deepcopy(self.doc)
            node=doc
            for k in selector:
                node=node[k]
            node[key]=bad
            with self.assertRaises(HTTPException):
                extract(json.dumps(doc).encode(), [ETHANOL], ETHANOL)

    def test_out_of_range_probability_is_not_qualified(self):
        self.doc["records"][0]["endpoints"]["BBB_Martins"]["raw_value"]=3.5
        out=extract(json.dumps(self.doc).encode(),[ETHANOL],ETHANOL)
        self.assertEqual(next(r for r in out["endpoints"] if r["endpoint_id"]=="BBB_Martins")["status"], "INVALID_OUTPUT_RANGE")

    def test_nonfinite_endpoint_is_missing_not_zero(self):
        self.doc["records"][0]["endpoints"]["BBB_Martins"].update(raw_value="nan",status="NONFINITE_OUTPUT")
        out=extract(json.dumps(self.doc).encode(),[ETHANOL],ETHANOL)
        self.assertIsNone(next(r for r in out["endpoints"] if r["endpoint_id"]=="BBB_Martins")["value"])
        self.assertTrue(any(r["status"] == "SOURCE_RANGE_VALID" for r in out["endpoints"]))

    def test_duplicate_keys_rejected(self):
        with self.assertRaises(HTTPException) as error:
            extract(b'{"records":[],"records":[]}',[ETHANOL],ETHANOL)
        self.assertEqual(error.exception.detail,"ADMET_DUPLICATE_JSON_KEY")
