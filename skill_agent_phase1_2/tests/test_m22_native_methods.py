"""Engineering fixtures for M2.2 pose eligibility, source scope and mixed outputs."""
import unittest
from contextlib import ExitStack
from unittest.mock import patch
from uuid import uuid4

from skill_agent_phase1_2.scientific import m22_native_geometry as geometry, m2_contact_methods as contacts
from skill_agent_phase1_2.backend import m2_output_reports, m2_output_figures, m2_outputs, m22_native_analysis
from fastapi import HTTPException


class NativeEligibility(unittest.TestCase):
    def setUp(self):
        self.yml = {"sequence":"GA","protein_chain":"X","ligand_chain":"Y"}
        self.atom = {"pdbx_pdb_model_num":"1", "auth_seq_id":"7","pdbx_pdb_ins_code":"",
                     "occupancy":"1","auth_asym_id":"K","label_asym_id":"X","group_pdb":"ATOM",
                     "label_seq_id":"2","label_comp_id":"ALA","type_symbol":"C","label_atom_id":"CA"}
        self.lig = {**self.atom, "label_asym_id":"Y","auth_asym_id":"Z","label_comp_id":"LIG",
                    "auth_seq_id":"334","group_pdb":"HETATM","type_symbol":"CL","label_atom_id":"CL1"}
        self.run = {"provenance":"ORIGINAL_INPUT_VERIFIED","sequence":"GA","canonical_positions":[31,35],"construct_id":"construct","molecule_id":"molecule",
                    "identity_hash":"identity","full_inchikey":"bound","ligand_formula":"ClH"}

    def test_labeled_and_author_numbering_without_bond_evidence(self):
        binding=geometry.capture([self.atom,self.lig],self.yml)
        status=geometry.fields(self.run,{"coordinate_binding":binding})
        self.assertEqual(status["geometry_qualification"],"QUALIFIED")
        self.assertEqual(status["coverage"],[35])
        self.assertIsNone(status["mapping"][0]["auth_seq_id"])
        self.assertEqual(status["ligand_instance"]["chain"],"Z")
        self.assertEqual(status["qualifications"]["plip"],"POSED_SDF_REQUIRED")
        unbound=geometry.fields({**self.run,"provenance":"PARTIAL_RUN_PROVENANCE"},{"coordinate_binding":binding})
        self.assertEqual(unbound["geometry_qualification"],"NATIVE_INPUT_OUTPUT_PROVENANCE_REQUIRED")
        bad=geometry.fields({**self.run,"ligand_formula":"C2H6"},{"coordinate_binding":binding})
        self.assertEqual(bad["geometry_qualification"],"NATIVE_LIGAND_INVENTORY_UNVERIFIED")
        with self.assertRaisesRegex(ValueError,"AMBIGUOUS"):
            geometry.capture([self.atom,self.lig,self.lig],self.yml)

    def test_sidecar_requires_exact_sample_and_source(self):
        item={3:{"coordinates_sha256":"coords"}}
        blob=b"synthetic identity fixture"
        spec={"sample_index":3,"member":"pose.sdf","sha256":geometry.sha(blob),"coordinates_sha256":"coords"}
        geometry.bound_sdfs({"pose.sdf":blob},{"native_pose_ligands":[spec]},item)
        self.assertEqual(item[3]["ligand_sdf_sha256"],geometry.sha(blob))
        with self.assertRaisesRegex(ValueError,"NOT_BOUND"):
            geometry.bound_sdfs({"pose.sdf":blob},{"native_pose_ligands":[spec]},item)

    def test_static_native_experimental_scope_without_seed(self):
        one={"research_id":"r","accession":"p","species":"human","method":contacts.DISTANCE,"protocol":"v",
             "scope_contract":contacts.SCOPE,"method_version":"v","status":"COMPUTED","source_review":"a",
             "mapping_basis":"b","sequence_sha256":"c","pose_id":"1","source_type":"M2_STANDARD_BOLTZ","seed":None,
             "rows":[{"canonical_position":12,"aa":"A"}]}
        two={**one,"source_type":"EXPERIMENTAL_COMPLEX","pose_id":"2","mapping_basis":"d"}
        contacts.qualify([one,two],4.0)
        for change,code in [({"accession":"other"},"SCOPE"),({"source_review":None},"REVIEW"),
                            ({"rows":[{"canonical_position":12,"aa":"G"}]},"CONFLICT")]:
            with self.subTest(change=change),self.assertRaisesRegex(ValueError,code):
                contacts.qualify([one,{**two,**change}],4.0)

    def test_snapshot_requires_its_own_frame_and_contact_evidence(self):
        study={"display_name":"study","target_accession":"T","species":"Homo sapiens","objective":"test","revision":1}
        rid, run_id, native, exp, frame_id = [str(uuid4()) for _ in range(5)]
        run={"id":run_id,"adapter":"BOLTZ_NATIVE_V1","poses":[{"pose_id":native}]}
        frame={"id":frame_id,"coordinates":{native:"nc",exp:"ec"},"inputs":{native:{"source_type":"M2_STANDARD_BOLTZ"},exp:{}},
               "metrics_sha256":"transform"}
        source={"label":"experimental","accession":"T","species":study["species"],"ligand_inchikey":"chem",
                "source_sha256":"sc","ligand_sha256":"sdf","mapping_evidence":"mapping"}
        pair={"id":"pair","left_pose":native,"right_pose":exp,"method":contacts.DISTANCE,"artifact_hash":"pair-data"}
        raw=b'{"left":{"pose_id":"native"},"right":{"pose_id":"EXPID","analysis_id":"reviewed"},"input_hashes":["x","frozen"]}'
        raw=raw.replace(b'EXPID',exp.encode())
        with ExitStack() as ctx:
            def mock(module, name, **kwargs):
                return ctx.enter_context(patch.object(module,name,**kwargs))
            mock(m2_outputs,"lookup",return_value=study)
            mock(m2_outputs,"owned",side_effect=lambda c,r,i,k:run if k==m2_outputs.predictions.RUN else {"source_type":"EXPERIMENTAL_COMPLEX"})
            mock(m2_outputs.predictions,"qualified_read",side_effect=lambda row:row)
            mock(m2_outputs,"summarizes",return_value=[])
            mock(m2_outputs.m2_alignment,"source",return_value=source)
            mock(m2_outputs.m2_historical_assets,"project",return_value={k:[] for k in ("molecules","constructs","lineage","evidence")})
            frames=mock(m2_outputs.m2_alignment,"snapshots",return_value=[frame])
            records=mock(m2_outputs,"records",side_effect=lambda c,r,k:[pair] if k=="M2_CONTACT_PAIR" else [])
            mock(m2_outputs,"get_blob",side_effect=lambda h:raw if h=="pair-data" else b"verified bytes")
            exp_result=mock(m22_native_analysis,"experimental_result",return_value={"id":"reviewed","result_sha256":"frozen","source_review":"review"})
            out=m2_outputs.capture(None,rid,[run_id],exp,frame_id)
            self.assertEqual(out["experimental_references"][0]["source_sha256"],"sc")
            self.assertEqual(out["experimental_results"][0]["artifact_hash"],"frozen")
            exp_result.return_value={"id":"wrong","result_sha256":"frozen","source_review":"review"}
            with self.assertRaises(HTTPException) as error:
                m2_outputs.capture(None,rid,[run_id],exp,frame_id)
            self.assertEqual(error.exception.detail,"EXPERIMENTAL_COMPARISON_BINDING_CHANGED")
            records.side_effect=lambda c,r,k:[]
            with self.assertRaises(HTTPException) as error:
                m2_outputs.capture(None,rid,[run_id],exp,frame_id)
            self.assertEqual(error.exception.detail,"SAVED_NATIVE_EXPERIMENTAL_COMPARISON_REQUIRED")
            frames.return_value=[{**frame,"coordinates":{exp:"ec","another-pose":"bad"}}]
            with self.assertRaises(HTTPException) as error:
                m2_outputs.capture(None,rid,[run_id],exp,frame_id)
            self.assertEqual(error.exception.detail,"EXACT_NATIVE_EXPERIMENTAL_FRAME_REQUIRED")

    def test_report_and_figure_bind_experimental_name(self):
        r={"id":"run","full_inchikey":"k","role":"PARENT","ligand_name":"Parent","poses":[{"pose_id":"native"}],
           "affinity":{"ic50_like_nm":None,"raw":{}},"confidence":{},"seed":None,"selected_index":None,
           "confidence_scope":"STRUCTURE_STAGE_SAMPLE","provenance":"HISTORICAL","limitations":[]}
        reference={"pose_id":"ref","label":"Experimental ligand","accession":"target","ligand_inchikey":"ref-key","source_sha256":"exp-hash"}
        snapshot={"study":{"display_name":"Study","target_accession":"target","species":"human","objective":"obj"},
                  "runs":[r],"summaries":[],"experimental_references":[reference],"lineage":[],"results":[],
                  "alignments":[],"evidence":[],"groups":[]}
        pair=({"left_pose":"native","right_pose":"ref"},{"method":contacts.DISTANCE,"threshold":4,
              "common_coverage":[1],"jaccard":None})
        figure=m2_output_figures.build(snapshot,[pair],[])["pairwise-jaccard"]
        self.assertEqual(figure["rows"],[["Parent","Experimental ligand",None]])
        tables=m2_output_reports.report(snapshot,[pair],"en","summary")[2]
        self.assertTrue(any("exp-hash" in row for _,rows in tables for row in rows))
