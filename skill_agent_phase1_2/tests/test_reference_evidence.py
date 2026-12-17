"""Offline regression tests for bounded dispatch, scope, reference admission and pagination."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ..scientific import public_evidence_transport as net
from ..scientific import reference_evidence as science


class PublicBoundary(unittest.TestCase):
    def setUp(self):
        self.space=tempfile.TemporaryDirectory()
        self.root=Path(self.space.name)
        self.transport=net.Transport(self.root)
        self.url="https://rest.uniprot.org/uniprotkb/Q15391.json"

    def tearDown(self):
        self.space.cleanup()

    def test_no_redirect_or_private_destination(self):
        for url in ("http://rest.uniprot.org/u","https://127.0.0.1/x",
                    "https://rest.uniprot.org@127.0.0.1/x","https://rest.uniprot.org:8000/x"):
            with self.assertRaisesRegex(net.PublicFetchError,"DESTINATION_DENIED"):
                self.transport.read("uniprot",url)
        self.assertIsNone(net.NoRedirect().redirect_request(None,None,None,None,None,"https://example.com"))

    def test_capped_failed_or_uncertain_dispatch_never_sends_again(self):
        key=hashlib.sha256(self.url.encode()).hexdigest()
        ledger=[{"source":"uniprot","key":str(i),"status":0,"dispatch_unix":0} for i in range(3)]
        (self.root/"requests.json").write_text(json.dumps(ledger))
        with patch.object(net,"build_opener",side_effect=AssertionError("network forbidden")):
            with self.assertRaisesRegex(net.PublicFetchError,"REQUEST_BUDGET_EXHAUSTED"):
                self.transport.read("uniprot",self.url)
            ledger[-1].update(key=key,status="DISPATCHED")
            (self.root/"requests.json").write_text(json.dumps(ledger))
            with self.assertRaisesRegex(net.PublicFetchError,"DISPATCHED"):
                self.transport.read("uniprot",self.url)

    def test_cache_sha_and_cancellation(self):
        key=hashlib.sha256(self.url.encode()).hexdigest()
        raw=b'{"ok": true}'
        h=hashlib.sha256(raw).hexdigest()
        (self.root/h).write_bytes(raw)
        (self.root/"requests.json").write_text(json.dumps([{"key":key,"source":"uniprot","status":200,"sha256":h}]))
        with patch.object(net,"build_opener",side_effect=AssertionError("network forbidden")):
            self.assertEqual(self.transport.json("uniprot",self.url)[0],{"ok":True})
            (self.root/h).write_bytes(b"changed")
            with self.assertRaisesRegex(net.PublicFetchError,"CACHE_HASH_MISMATCH"):
                self.transport.read("uniprot",self.url)
            with self.assertRaisesRegex(net.PublicFetchError,"CANCELLED"):
                net.Transport(self.root,lambda:True).read("uniprot","https://rest.uniprot.org/other")

    def test_single_writer_and_release(self):
        p=self.root/"job.lock"
        with net.try_lock(p) as a, net.try_lock(p) as b:
            self.assertTrue(a)
            self.assertFalse(b)
        with net.try_lock(p) as c:
            self.assertTrue(c)


class ScientificScope(unittest.TestCase):
    def test_private_text_is_never_a_public_query(self):
        with self.assertRaisesRegex(ValueError,"PUBLIC_ACCESSION_REQUIRED"):
            science.discover("private molecular SMILES","GENERAL",None)

    def test_unverified_target_stops_before_further_queries(self):
        class Source:
            def json(self,source,url):
                if source!="uniprot":
                    raise AssertionError("further query")
                return {"primaryAccession":"P00533"}, {"sha256":"0"*64}
        result=science.discover("Q15391","ANTAGONIST",Source())
        self.assertEqual(result["references"],[])
        self.assertEqual(result["papers"],[])
        self.assertIn("Public target accession not verified",result["limitations"])


if __name__=="__main__":
    unittest.main()
