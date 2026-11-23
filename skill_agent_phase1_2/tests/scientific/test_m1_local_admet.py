"""Optional real CPU calculation using the independently installed local runtime."""
import hashlib
import json
import os
import unittest

from skill_agent_phase1_2.backend.cpu_admet import EXPECTED, extract
from skill_agent_phase1_2.scientific.m1_admet import invoke


@unittest.skipUnless(os.environ.get("ASSIGN_ADMET_PYTHON") or os.environ.get("ASSIGN_ADMET_WSL_PYTHON"),
                     "Requires a configured local ADMET-AI CPU runtime")
class OfflineADMET(unittest.TestCase):
    smiles = "CCO"
    key = "LFQSCWFLJHTTHZ-UHFFFAOYSA-N"

    def test_identity_mismatch_stops_before_prediction(self):
        with self.assertRaisesRegex(ValueError, "ADMET_SELECTED_IDENTITY_MISSING"):
            invoke(self.smiles, "QUSNBJAOOMFDIB-UHFFFAOYSA-N")

    def test_real_endpoint_range_and_file_readback(self):
        result = invoke(self.smiles, self.key)
        self.assertEqual(result["execution_provenance"], "REAL_COMPUTED")
        self.assertFalse(result["experimental_measurements"])
        self.assertEqual(result["provenance"]["device"], "cpu")
        self.assertEqual(len(set(result["provenance"]["checkpoint_hashes"])), 10)
        request = json.dumps({"smiles": self.smiles, "key": self.key}, sort_keys=True).encode()
        self.assertEqual(result["input_sha256"], hashlib.sha256(request).hexdigest())
        record = result["records"][0]
        self.assertEqual((record["canonical_isomeric_smiles"], record["full_inchikey"]), (self.smiles, self.key))
        self.assertEqual(set(record["endpoints"]), set(EXPECTED))
        candidate = {"mol_id": "DEMO-ETHANOL", "identity_hash": "a"*64,
                     "identity": {"full_inchikey": self.key, "canonical_isomeric_smiles": self.smiles}}
        imported = extract(json.dumps(result, sort_keys=True, allow_nan=False).encode(), [candidate], candidate)
        self.assertEqual(imported["provenance"], "REPLAYED")
        self.assertEqual(imported["applicability"], "NOT_ESTABLISHED")
        for endpoint in imported["endpoints"]:
            source = record["endpoints"][endpoint["endpoint_id"]]
            self.assertEqual(endpoint["units"], source["units"])
            if source["status"] != "RANGE_VALID":
                self.assertEqual(endpoint["status"], source["status"])
