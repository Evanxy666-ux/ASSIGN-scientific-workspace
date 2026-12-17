"""Input contracts exercised by large Chrome captures and partial job recovery."""
import unittest
from unittest.mock import Mock, patch

from pydantic import ValidationError

from skill_agent_phase1_2.backend import m2_analysis_jobs as jobs
from skill_agent_phase1_2.backend.m2_alignment import Capture


class BrowserRegressions(unittest.TestCase):
    def test_molstar_hd_payload_fits_existing_transport(self):
        values = dict(view="pocket", png_base64="A" * 3_458_844, png_sha256="1" * 64,
                      coordinates={}, renderer="Mol* 5.13.1", camera={}, visibility={})
        self.assertEqual(Capture(**values).renderer, "Mol* 5.13.1")
        with self.assertRaises(ValidationError):
            Capture(**{**values, "renderer": "Moll 5.13.1"})
        with self.assertRaises(ValidationError):
            Capture(**{**values, "png_base64": "A" * (4 * 1024 * 1024)})

    def test_resume_partial_retains_original_attempt_and_double_click_is_idempotent(self):
        conn = Mock()
        prior = {"kind": jobs.END, "metadata": {"id":"first", "status":"PARTIAL"}}
        queued = {"kind": jobs.RESUME, "metadata":{"id":"second", "status":"QUEUED"}}
        with patch.object(jobs,"owned_job",return_value={"id":"job"}), \
             patch.object(jobs,"latest_event",side_effect=[prior,queued]), \
             patch.object(jobs,"ticket",return_value=(queued["metadata"],True)) as save:
            first = jobs.control(conn,"r","job",jobs.RESUME)
            second = jobs.control(conn,"r","job",jobs.RESUME)
        self.assertEqual(first,second)
        self.assertEqual(save.call_count,1)
        self.assertEqual(save.call_args.args[3], jobs.digest(["job",jobs.RESUME,"first"]))
        self.assertEqual(prior["metadata"]["status"],"PARTIAL")
