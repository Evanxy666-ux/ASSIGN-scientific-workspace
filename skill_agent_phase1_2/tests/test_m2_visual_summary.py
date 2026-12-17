"""Presentation-only checks on synthetic inputs; no scientific execution or persistent state."""

import io
import json
import unittest
from zipfile import ZipFile

from PIL import Image

from skill_agent_phase1_2.backend.m2_visual_summary import _display_png, _distance, _read, _sha


class TestFrozenVisualInputs(unittest.TestCase):
    @staticmethod
    def color_panel():
        panel = Image.new("RGBA", (100, 80), (255, 255, 255, 255))
        panel.paste((35, 106, 136, 255), (30, 20, 60, 50))
        # Preserve very faint pixels around the protein cartoon.
        panel.putpixel((61, 51), (254, 255, 255, 255))
        buffer = io.BytesIO()
        panel.save(buffer, format="PNG")
        return buffer.getvalue()

    def test_global_crop_keeps_faint_ink_and_padding(self):
        raw = self.color_panel()
        display, provenance = _display_png(raw, {"width": 100, "height": 80}, "GLOBAL")
        self.assertEqual(provenance["ink_bbox"], [30, 20, 62, 52])
        self.assertEqual(provenance["crop_rect"], [28, 18, 64, 54])
        with Image.open(io.BytesIO(raw)) as source, Image.open(io.BytesIO(display)) as crop:
            self.assertEqual(source.crop((28, 18, 64, 54)).tobytes(), crop.tobytes())

    def test_pocket_uses_original_png_bytes(self):
        raw = self.color_panel()
        display, provenance = _display_png(raw, {"width": 100, "height": 80}, "POCKET")
        self.assertEqual(display, raw)
        self.assertEqual(provenance["crop_rect"], [0, 0, 100, 80])
        self.assertEqual(provenance["source_png_sha256"], provenance["display_png_sha256"])

    def test_wrong_figure_dimensions_are_not_used(self):
        with self.assertRaisesRegex(ValueError, "size or format"):
            _display_png(self.color_panel(), {"width": 80, "height": 100}, "GLOBAL")

    def test_hash_mismatch_rejected_before_display(self):
        with ZipFile(io.BytesIO(), "w") as package:
            package.writestr("figures/source", b"unexpected bytes")
            with self.assertRaisesRegex(ValueError, "Frozen member hash mismatch"):
                _read(package, "figures/source", _sha(b"authorized bytes"))

    def test_empty_union_and_zero_overlap_are_distinct(self):
        with ZipFile(io.BytesIO(), "w") as package:
            sources = []
            for cutoff in (3.5, 4.0, 4.5, 5.0):
                union = [] if cutoff == 3.5 else [10, 11]
                result = {"research_id": "study", "status": "COMPUTED", "method": "HEAVY_ATOM_DISTANCE",
                          "threshold": cutoff, "left": {"pose_id": "native", "only": union[:1]},
                          "right": {"pose_id": "reference", "only": union[1:]}, "common_coverage": [10, 11],
                          "jaccard": 0.0 if union else None, "intersection_size": 0, "union_size": len(union),
                          "shared": [], "union": union}
                data = json.dumps(result).encode()
                package.writestr(f"evidence/pairs/{cutoff}.json", data)
                sources.append({"id": str(cutoff), "threshold": cutoff, "artifact_hash": _sha(data),
                                "left_pose": "native", "right_pose": "reference", "method": result["method"]})
            rows, primary = _distance(package, {"research_id": "study", "pairs": sources}, "native", "reference")
            self.assertEqual([row["jaccard"] for row in rows], ["未定义", "0.0000", "0.0000", "0.0000"])
            self.assertEqual(primary[1:], (1, 1))
            with self.assertRaisesRegex(ValueError, "does not describe this pair"):
                _distance(package, {"research_id": "study", "pairs": sources}, "another-pose", "reference")
