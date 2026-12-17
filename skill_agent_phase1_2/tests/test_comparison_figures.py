"""Offline figure, orientation, export and report regression for synthetic saved evidence."""
import csv
import hashlib
import io
import json
import os
import struct
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch
from uuid import UUID

from fastapi import HTTPException
from PIL import Image
from skill_agent_phase1_2.backend import comparison_graphics as graphics
from skill_agent_phase1_2.backend import cpu_discovery_reports as reports
from skill_agent_phase1_2.backend import cpu_molecule_library as library

NS={"s":"http://www.w3.org/2000/svg"}


def materials():
    endpoints={i:{"id":i,"name":n,"role":"TECHNICAL_TEST","grade":"A","source":i*64,"smiles":s}
               for i,n,s in [("a","A sample","CC"),("b","=B sample","CCC")]}
    pair={"id":"22718c9c-b44f-4308-8732-09509fa7f3fa","artifact_hash":"e"*64,
          "left_id":"a","right_id":"b","left_source":"a"*64,"right_source":"b"*64,
          "subjects":endpoints,"method":library.METHODS["CHIRAL"],"rdkit_version":"2026.03.4",
          "input_key":library.pair_key(endpoints["a"],endpoints["b"],"CHIRAL"),
          "similarity":0.25,"status":"COMPUTED","scaffold_match":None,"left_scaffold":"","right_scaffold":"",
          "properties":[{"key":"MW","label":"Molecular weight","unit":"Da","left":30.0,"right":44.0,"delta":14.0},
                        {"key":"Formula","label":"Formula","unit":"","left":"C2H6","right":"C3H8","delta":"+1 C, +2 H"}]}
    return endpoints,pair


class FigureTests(unittest.TestCase):
    def test_verified_pair_order_source_and_signed_delta(self):
        _,r=materials()
        spec,_=library.figure_inputs(None,"test-research",r,reverse=True)
        self.assertEqual(spec["left"],["b"])
        self.assertEqual(spec["right"],["a"])
        self.assertEqual(spec["properties"][0]["delta"],-14)
        self.assertEqual(spec["properties"][1]["delta"],"-1 C, -2 H")
        forward,_=library.figure_inputs(None,"test-research",r)
        self.assertNotEqual(forward["snapshot_sha256"],spec["snapshot_sha256"])
        modified=dict(r["subjects"]["a"],smiles="CCC")
        with self.assertRaises(HTTPException):
            library.figure_inputs(None,"test-research",dict(r,subjects={"a":modified,"b":r["subjects"]["b"]}))
        parsed=list(csv.reader(io.StringIO(graphics.csv_bytes(spec).decode("utf-8-sig"))))
        self.assertIn(["'=B sample","A sample","0.25",""],parsed)

    def test_legacy_input_must_match_saved_key(self):
        endpoints,row=materials()
        row.pop("subjects")
        with patch.object(library,"catalog",return_value=endpoints):
            spec,_=library.figure_inputs(None,"test-research",row)
            self.assertEqual(spec["subjects"]["a"]["name"],"A sample")
        with patch.object(library,"catalog",return_value={}):
            with self.assertRaises(HTTPException): library.figure_inputs(None,"test-research",row)

    def test_mixed_legacy_and_current_screen_roles_preserve_identity(self):
        endpoints,row=materials()
        screen="screen:v:abc"
        subject=dict(endpoints.pop("a"),id=screen,role="CANDIDATE")
        endpoints[screen]=subject
        row=dict(row,left_id=screen,subjects={k:library.figure_subject(v) for k,v in endpoints.items()},
                 input_key=library.pair_key(subject,endpoints["b"],"CHIRAL"))
        legacy=dict(row)
        legacy.pop("subjects")
        matrix={"id":"m","artifact_hash":"f"*64,"left":[screen],"right":["b"],
                "rows":[legacy,row],"method":row["method"]}
        with patch.object(library,"catalog",return_value=endpoints):
            for sequence in ([legacy,row],[row,legacy]):
                spec,_=library.figure_inputs(None,"r",dict(matrix,rows=sequence),True)
                self.assertEqual(spec["subjects"][screen]["role"],"SCREENED_MOLECULE")
            renamed=dict(row,subjects={**endpoints,screen:dict(subject,name="Another subject")})
            with self.assertRaises(HTTPException):
                library.figure_inputs(None,"r",dict(matrix,rows=[legacy,renamed]),True)

    def test_matrix_zero_failure_and_missing(self):
        endpoints,pair=materials()
        restricted={**pair,"left_id":"b","right_id":"a","status":"RESTRICTED","error":"FULL_STEREO_REQUIRED","similarity":None}
        matrix={"id":"m","artifact_hash":"f"*64,"left":["a","b"],"right":["a","b"],
                "rows":[dict(pair,similarity=0.0),restricted],"method":pair["method"]}
        spec=graphics.spec_for("r",matrix,endpoints,True)
        tree=ET.fromstring(graphics.render_svg(spec,"heatmap"))
        labels=[node.text for node in tree.findall(".//s:text",NS)]
        self.assertIn("0",labels)
        self.assertIn("Restricted",labels)
        self.assertEqual(labels.count("N/C"),2)
        matrix["rows"][1]=dict(restricted,method=library.METHODS["CONNECTIVITY"])
        with self.assertRaises(HTTPException):
            graphics.spec_for("r",matrix,endpoints,True)

    def test_delta_axis_uses_native_values_and_legacy_is_reproducible(self):
        _,row=materials()
        previous,_=library.figure_inputs(None,"r",row,version=graphics.LEGACY_VERSION)
        spec,_=library.figure_inputs(None,"r",row)
        legacy=ET.fromstring(graphics.render_svg(previous,"differences"))
        current=ET.fromstring(graphics.render_svg(spec,"differences"))
        self.assertEqual(float(legacy.find(".//s:circle",NS).get("cx")),694.0)
        self.assertAlmostEqual(float(current.find(".//s:circle",NS).get("cx")),400+294*(14+44)/88,places=2)
        labels=[node.text for node in current.findall(".//s:text",NS)]
        self.assertIn("-44",labels)
        self.assertIn("44",labels)
        self.assertNotEqual(previous["snapshot_sha256"],spec["snapshot_sha256"])

    def test_single_source_svg_png_and_pdf(self):
        _,row=materials()
        spec,_=library.figure_inputs(None,"test-research",row)
        svg=graphics.render_svg(spec,"differences")
        metadata=json.loads(ET.fromstring(svg).find("s:metadata",NS).text)
        self.assertEqual(metadata["snapshot_sha256"],spec["snapshot_sha256"])
        self.assertEqual(metadata["properties"][0]["delta"],14)
        png=graphics.render_png(svg)
        with Image.open(io.BytesIO(png)) as im:
            self.assertEqual(max(im.size),3000)
            self.assertEqual(im.info["SourceSVG_SHA256"],hashlib.sha256(svg).hexdigest())
        from skill_agent_phase1_2.backend.report_pdf import report_pdf
        pdf=report_pdf("Offline test","Synthetic values",[(["L","R"],[["30","44"]])],
                       "en","f"*64,[("Property differences",png)])
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertIn(b"/Subtype /Image",pdf)

    def test_summary_preserves_detailed_limits_in_archive(self):
        items=["A: chemical identity QC (UNDEFINED_STEREO)","B: chemical identity QC (UNDEFINED_STEREO)",
               "A: chemical identity QC (UNDEFINED_STEREO)","europepmc: REQUEST_BUDGET_EXHAUSTED","another source condition"]
        original=list(items)
        self.assertIn("2 public compound records have unresolved stereochemistry.",reports.summary_limits(items,"en"))
        self.assertIn("Europe PMC",reports.summary_limits(items,"zh")[1])
        self.assertEqual(items,original)
        self.assertEqual(len(reports.summary_limits(items,"zh")),3)
        self.assertNotIn("REQUEST_BUDGET_EXHAUSTED"," ".join(reports.summary_limits(items,"en")))

    def test_assay_endpoints_and_immutable_report(self):
        assay={"raw_endpoint":"pKd","raw_value":"9.37","endpoint":"Kd","value":"0.4266",
               "relation":"=","units":"nM","assay_id":"CHEMBL1833711","primary_publication":{"pmid":"21870877"}}
        text=reports.assay_text(assay,"en")
        self.assertIn("pKd 9.37",text)
        self.assertIn("Kd = 0.4266 nM",text)
        self.assertNotIn("IC50",text)
        self.assertIsNone(library.EMPTY_SCORES["experimental_activity"])
        self.assertIsNone(library.EMPTY_SCORES["affinity"])


if __name__=="__main__":
    unittest.main()
