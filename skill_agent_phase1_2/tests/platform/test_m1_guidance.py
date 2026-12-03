import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from skill_agent_phase1_2.backend.cpu_guidance import INDEX, lookup, router


class CPUGuidanceTests(unittest.TestCase):
    def test_real_errors_share_language_independent_fingerprint(self):
        for code in ("CSV_INVALID_HEADERS", "UNDEFINED_STEREO", "ARTIFACT_HASH_MISMATCH",
                     "ADMET_ENDPOINT_UNIT_OR_TYPE_MISMATCH", "PLIP_LIGAND_STEREO_OR_IDENTITY"):
            zh = lookup(code, "zh")
            en = lookup(code, "en")
            self.assertTrue(zh["matched"])
            self.assertEqual(zh["fingerprint"], en["fingerprint"])
            self.assertNotEqual(zh["action"], en["action"])
            self.assertEqual(en["recovery"], "GUIDANCE_ONLY")
        self.assertEqual(len({lookup(c)["fingerprint"] for c in INDEX}), len(INDEX))

    def test_unknown_raw_input_is_never_returned(self):
        marker = "user-supplied study text / unused location"
        out = lookup(marker)
        self.assertFalse(out["matched"])
        self.assertIsNone(out["fingerprint"])
        self.assertNotIn(marker, str(out))
        self.assertEqual(lookup("X" * 200), out)

    def test_route_only_reads_fixed_guidance(self):
        app = FastAPI()
        app.include_router(router())
        with TestClient(app) as client:
            url = "/api/v1/cpu/guidance/UNDEFINED_STEREO"
            self.assertEqual(client.get(url,params={"lang":"en"}).json(), lookup("UNDEFINED_STEREO","en"))
            self.assertEqual(client.post(url).status_code, 405)
            self.assertEqual(client.get(url,params={"lang":"invalid"}).status_code, 422)
