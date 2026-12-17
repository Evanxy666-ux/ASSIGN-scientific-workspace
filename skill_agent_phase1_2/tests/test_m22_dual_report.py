"""Stage 6 report contract. All object identities and coordinates here are engineering fixtures."""
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import unittest
from unittest.mock import Mock, patch
import zipfile
import zlib

from fastapi import HTTPException
from skill_agent_phase1_2.backend import m2_mixed_report as mixed, m2_outputs as outputs
from skill_agent_phase1_2.tests.test_m2_outputs import run, snap


def synthetic_png(color):
    def chunk(name, body):
        return struct.pack(">I",len(body)) + name + body + struct.pack(">I",zlib.crc32(name+body))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR",struct.pack(">IIBBBBB",1,1,8,2,0,0,0)) +
            chunk(b"IDAT",zlib.compress(bytes((0,*color)))) + chunk(b"IEND",b""))


class DualReport(unittest.TestCase):
    def setUp(self):
        self.blobs = {}
        self.run = run("run", "engineering-parent", 27)
        self.run.update(pose_id="moving", construct_id="construct", adapter="BOLTZ_NATIVE_V1",
                        selected_index=None, confidence_scope="STRUCTURE_STAGE_SAMPLE",
                        confidence={"0":{"iptm":0, "ligand_iptm":0.8, "confidence_score":0.7}},
                        poses=[{"pose_id":"moving","sample_index":0,"layer":"STRUCTURE_STAGE",
                                "coordinates_sha256":self.put(b"fixture-source-moving")}])
        self.ref = {"pose_id":"anchor","label":"Engineering reference","accession":"test",
                    "ligand_inchikey":"engineering-ligand","source_sha256":self.put(b"fixture-source-anchor")}
        self.frames, self.captures = [], []
        for mode, color in (("GLOBAL",(8,60,100)),("POCKET",(120,10,75))):
            pocket = mode == "POCKET"
            coords = {pid:self.put((mode+pid).encode()) for pid in ("moving","anchor")}
            inputs = {"moving":{"source_type":"M2_STANDARD_BOLTZ","source_sha256":self.run["poses"][0]["coordinates_sha256"]},
                      "anchor":{"source_sha256":self.ref["source_sha256"]}}
            frame = dict(id=mode + "-fixture", mode=mode, status="COMPLETED", research_id="engineering",
                         region_source="anchor" if pocket else None, pocket_region_angstrom=6 if pocket else None,
                         anchor_id="anchor",coordinates=coords,inputs=inputs,mapping_evidence={"fixture":True},
                         common_framespace_status="GEOMETRICALLY_SUPPORTED_REVIEW_COVERAGE")
            fits = {k:dict(fit_count=3,fitted_sites=[1,2,3],rotation=[[1,0,0],[0,1,0],[0,0,1]],
                          translation=[0,0,0],coverage=0.5,rmsd_angstrom=None if k=="anchor" else 1.5)
                    for k in coords}
            frame["metrics_sha256"] = self.put(outputs.encode({**frame,"members":fits}))
            frame["fit_summary"] = {k:{v:f[v] for v in ("fit_count","coverage","rmsd_angstrom")} for k,f in fits.items()}
            self.frames.append(frame)
            self.captures.append(dict(frame_id=frame["id"],view="pocket" if pocket else "whole",
                                      coordinates=coords, metrics_sha256=frame["metrics_sha256"],
                                      png_sha256=self.put(synthetic_png(color)),renderer="Engineering fixture"))
        self.ids = [f["id"] for f in self.frames]

    def put(self,raw):
        h=hashlib.sha256(raw).hexdigest()
        self.blobs[h]=raw
        return h

    def test_frame_and_capture_bindings_are_separate(self):
        with patch.object(mixed,"get_blob",side_effect=self.blobs.__getitem__):
            mixed.verify_frames(self.frames,self.ids,self.ref,self.run)
            for frames, ids in ((self.frames[:1],self.ids), (self.frames,[self.ids[0]]*2),
                                ([self.frames[0],dict(self.frames[1],anchor_id="else")],self.ids),
                                ([self.frames[0],dict(self.frames[1],pocket_region_angstrom=4)],self.ids)):
                with self.assertRaises(HTTPException):
                    mixed.verify_frames(frames,ids,self.ref,self.run)
            images=mixed.select_figures(self.frames,self.captures)
            self.assertNotEqual(images["whole"]["frame_id"], images["pocket"]["frame_id"])
            with self.assertRaises(HTTPException):
                mixed.select_figures(self.frames,[self.captures[0],dict(self.captures[1],frame_id=self.ids[0])])

    def case(self):
        value = snap([self.run])
        value.update(version=mixed.VERSION, research_id="engineering",runtime_commit=None,
                     experimental_references=[self.ref],results=[],experimental_results=[],lineage=[],
                     alignments=self.frames, molstar={c["view"]:c for c in self.captures},
                     plip_status={"native":{"state":"COMPUTED_ZERO","contacts":0},
                                  "experimental":{"status":"BLOCKED","reason":"Engineering fixture chemical restriction"},
                                  "paired_jaccard":None})
        data=[]
        for i, distance in enumerate((3.5,4.0,4.5,5.0)):
            d={"scope_kind":"PAIRWISE","method":"HEAVY_ATOM_DISTANCE","research_id":"engineering","threshold":distance,
               "left":{"pose_id":"moving","analysis_id":"computed","only":[]},
               "right":{"pose_id":"anchor","analysis_id":"reviewed","only":[4] if i else []},
               "input_hashes":["native-distance","exp-distance"],"common_coverage":[4,8],
               "intersection_size":0,"union_size":1 if i else 0,"shared":[],"union":[4] if i else [],
               "jaccard":0 if i else None,"reason":None if i else "EMPTY_POSITIVE_UNION"}
            m={"id":str(i),"left_pose":"moving","right_pose":"anchor","method":d["method"],"threshold":distance,
               "artifact_hash":self.put(outputs.encode(d))}
            data.append((m,d))
        value["pairs"]=[m for m,_ in data]
        return value, data

    def test_four_thresholds_require_paired_sources(self):
        case, pairs=self.case()
        distance={"id":"computed", "pose_id":"moving","method":"HEAVY_ATOM_DISTANCE","artifact_hash":"native-distance"}
        self.blobs[distance["artifact_hash"]]=b"fixture native result"
        case["results"]=[distance]
        self.ref["ligand_sha256"]=self.put(b"fixture ligand")
        with patch.object(mixed,"get_blob",side_effect=self.blobs.__getitem__), \
             patch.object(mixed.native,"experimental_result", return_value={
                 "id":"reviewed","pose_id":"anchor","result_sha256":"exp-distance"}), \
             patch.object(mixed,"native_sources",return_value={"pose_id":"moving"}), \
             patch.object(mixed,"plip_status",return_value=case["plip_status"]):
            mixed.verify_results(None,"engineering",case,self.ref)
            old=case["pairs"]
            case["pairs"]=old[:-1]
            with self.assertRaises(HTTPException):
                mixed.verify_results(None,"engineering",case,self.ref)
            case["pairs"]=old
            swapped=dict(pairs[0][1],input_hashes=["exp-distance","native-distance"])
            with self.assertRaises(HTTPException):
                mixed.verify_distance(swapped,old[0],distance,{"id":"reviewed","pose_id":"anchor","result_sha256":"exp-distance"},"engineering")
            corrupted=dict(pairs[0][1],input_hashes=["another","exp-distance"])
            old[0]["artifact_hash"]=self.put(outputs.encode(corrupted))
            with self.assertRaises(HTTPException):
                mixed.verify_results(None,"engineering",case,self.ref)

    def test_native_pose_sources_are_owned_and_independent_of_run_artifacts(self):
        r=self.run
        r.update(molecule_id="molecule", construct_id="construct")
        originals={"input_yaml":self.put(b"yaml"),"runtime_receipt":self.put(b"receipt")}
        r["artifacts"]=originals.copy()
        sample=r["poses"][0]
        art={**originals, "coordinates":sample["coordinates_sha256"]}
        proof={"status":"REVIEWED_INPUT_GRAPH_AND_POSE_BINDING","sample_index":0,"full_inchikey":r["full_inchikey"],
               "input_yaml_sha256":art["input_yaml"], "runtime_receipt_sha256":art["runtime_receipt"],
               "coordinates_sha256":art["coordinates"]}
        for slot,field in (("ligand","posed_sdf_sha256"),("ligand_graph","graph_sha256"),
                           ("ligand_capture","capture_sha256"),("ligand_atom_map","map_sha256")):
            art[slot]=proof[field]=self.put(slot.encode())
        sample["native_chemistry"]=proof
        pose={"id":"moving","research_id":"engineering","source_type":"M2_STANDARD_BOLTZ","molecule_id":"molecule",
              "construct_id":"construct","seed":17,"artifacts":art,"native_chemistry":proof,"label":"fixture",
              "layer":"STRUCTURE_STAGE","ligand_instance":{"chain":"B"}}
        with patch.object(mixed.predictions,"pose",return_value=pose), patch.object(mixed,"get_blob",side_effect=self.blobs.__getitem__):
            saved=mixed.native_sources(None,"engineering",r)
            manifest=outputs.source_manifest({"runs":[r],"alignments":[],"native_pose_sources":[saved]})
            self.assertIn("bound-source/native/moving/ligand_atom_map",[x["resource"] for x in manifest])
            self.assertNotIn("ligand_atom_map",r["artifacts"])
            case, _ = self.case()
            case["native_pose_sources"] = [saved]
            report = {"snapshot_sha256":self.put(outputs.encode(case)), "figures":{}, "reports":{}}
            with patch.object(outputs,"get_blob",side_effect=self.blobs.__getitem__):
                with zipfile.ZipFile(io.BytesIO(outputs.package(report))) as archive:
                    self.assertEqual(archive.read("evidence/native-pose/moving/ligand_atom_map"),b"ligand_atom_map")
                    self.assertEqual(json.loads(archive.read("FIGURE_MANIFEST.json"))["native_pose_sources"],[saved])
            art["ligand"]=self.put(b"unrelated")
            with self.assertRaises(HTTPException):
                mixed.native_sources(None,"engineering",r)

    def test_recovery_only_renders_same_snapshot_and_one_durable_attempt(self):
        case,pairs=self.case()
        key=self.put(outputs.encode(case))
        originals={"en":{"summary":{"pdf":"initial-pdf"}}}
        original={"id":"oid","version":mixed.VERSION,"study":case["study"],"snapshot_sha256":key,
                  "reports":originals,"figures":{"chart":{"caption":"saved"}},"figure_count":1,"run_count":1}
        c=Mock()
        c.info.dsn="engineering"
        approved={"phase":outputs.fresh.ANALYSIS_PHASE,"sha256":"approved"}
        recovered={"en":{"summary":{"pdf":"recovered-pdf"}}}
        with patch.object(outputs,"owned",return_value=original), patch.object(outputs,"get_blob",side_effect=self.blobs.__getitem__), \
             patch.object(outputs.fresh,"current",return_value=approved), patch.object(outputs.fresh,"method_scope") as scope, \
             patch.object(outputs.psycopg,"connect") as db, patch.object(outputs,"ticket") as register, \
             patch.object(outputs.figures,"build",side_effect=AssertionError("figure regenerated")) as build, \
             patch.object(outputs,"store_documents",return_value=recovered) as render:
            register.side_effect=[({},True),({},True),({},False),({},False)]
            result=outputs.recover_render(c,"engineering","oid","LAYOUT")
            self.assertTrue(db.called and scope.called)
            self.assertEqual(result["reports"],recovered)
            render.assert_called_once_with(case,key,pairs,original["figures"])
            build.assert_not_called()
            self.assertEqual(self.blobs[key],outputs.encode(case))
            record=register.call_args.args
            self.assertEqual((record[2], record[3], record[4]["original_reports"]), (outputs.RENDER_RESULT,key,originals))
            self.assertEqual(original["reports"], originals)
            self.assertEqual(record[4]["figures"],original["figures"])
            self.assertEqual(record[4]["parent_revision"],1)
            c.execute.return_value.fetchone.return_value={"metadata":{"reports":recovered,"figures":{"chart":{}}}}
            self.assertEqual(outputs.recover_render(c,"engineering","oid","FONT")["reports"],recovered)
            c.execute.return_value.fetchone.return_value=None
            with self.assertRaises(HTTPException) as pending:
                outputs.recover_render(c,"engineering","oid","FONT")
            self.assertEqual(pending.exception.status_code,409)
            self.assertEqual(render.call_count,1)

    def test_saved_report_routes_keep_revision_one_and_version_two(self):
        from contextlib import nullcontext
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from uuid import UUID

        case,pairs=self.case()
        rid,oid=UUID(int=81),UUID(int=82)
        key=self.put(outputs.encode(case))
        def files(tag):
            return {lang:{kind:{fmt:self.put(f"{tag}-{lang}-{kind}-{fmt}".encode()) for fmt in ("html","pdf")}
                          for kind in ("summary","archive")} for lang in ("zh","en")}
        old_files,new_files=files("original"),files("revised")
        fig=self.put(synthetic_png((40,80,120)))
        stored={"example":{"title":"Example","caption":"Source","hashes":{"png":fig}}}
        original={"id":str(oid),"snapshot_sha256":key,"figures":stored,"reports":old_files}
        revised={"metadata":{"figures":stored,"reports":new_files,**outputs.render_metadata(2),"parent_revision":1}}
        c=Mock()
        c.execute.return_value.fetchone.return_value=revised
        db=Mock()
        db.transaction.side_effect=lambda:nullcontext(c)
        app=FastAPI()
        app.include_router(outputs.router(db,Mock()))
        root=outputs.BASE.replace("{rid}",str(rid))+"/"+str(oid)
        with patch.object(outputs,"owned",return_value=original), patch.object(outputs,"get_blob",side_effect=self.blobs.__getitem__), TestClient(app) as client:
            for lang in ("zh","en"):
                for kind in ("archive","summary"):
                    for fmt in ("html","pdf"):
                        path=root+f"/{lang}/{kind}/{fmt}"
                        for query,expected in (("",old_files),("?revision=1",old_files),("?revision=2",new_files)):
                            response=client.get(path+query)
                            self.assertEqual(response.status_code,200)
                            self.assertEqual(response.headers["X-Content-SHA256"],expected[lang][kind][fmt])
                            self.assertEqual(response.content,self.blobs[expected[lang][kind][fmt]])
            for version in (1,2):
                response=client.get(root+"/figures/example/png",params={"revision":version})
                self.assertEqual(response.headers["X-Content-SHA256"],fig)
            old=client.get(root+"/package").content
            new=client.get(root+"/package?revision=2").content
            self.assertEqual(new,client.get(root+"/package?revision=2").content)
            with zipfile.ZipFile(io.BytesIO(old)) as oldzip, zipfile.ZipFile(io.BytesIO(new)) as newzip:
                self.assertEqual(set(oldzip.namelist()),set(newzip.namelist()))
                for name in oldzip.namelist():
                    if name.startswith(("figures/","evidence/")):
                        self.assertEqual(oldzip.read(name),newzip.read(name))
                for info in newzip.infolist():
                    self.assertEqual(info.date_time,(1980,1,1,0,0,0))
                self.assertEqual(json.loads(newzip.read("FIGURE_MANIFEST.json"))["template_version"],outputs.TEMPLATE_VERSION)
                self.assertNotIn("template_version",json.loads(oldzip.read("FIGURE_MANIFEST.json")))
            self.assertEqual(client.get(root+"/snapshot").content,self.blobs[key])

    def test_native_plip_outcomes_and_experimental_restriction(self):
        review={"id":"exp-review","method":"PLIP_CHEMICAL","status":"BLOCKED","reason":"fixture chemistry conflict",
                "manifest_sha256":self.put(b"fixture experimental review")}
        xml=self.put(b"<fixture/>")
        jobs=[{"id":"job","run_ids":["run"],"pose_ids":["moving"],"methods":["PLIP_CHEMICAL"]}]
        def project(c,r,k):
            if k == mixed.native.KIND:
                return jobs
            if k == "M2_PLIP_ATTEMPT_FAILURE":
                return [{"id":"failure","job_id":"job","pose_id":"moving","started":True,"reason":"WORKER_FAILED"}]
            return [{"id":"last","job_id":"job","stages":[stage]}]
        with patch.object(mixed.legacy,"records",return_value=[review]), patch.object(mixed.legacy,"qualify",return_value=review), \
             patch.object(mixed,"get_blob",side_effect=self.blobs.__getitem__), patch.object(mixed,"records",side_effect=project):
            for count,state in ((0,"COMPUTED_ZERO"),(2,"COMPUTED_POSITIVE")):
                doc={"status":"COMPUTED","pose_id":"moving","research_id":"engineering","contacts":[{}]*count,"xml_sha256":xml}
                row={"method":"NEW_PLIP","pose_id":"moving","artifact_hash":self.put(outputs.encode(doc))}
                result=mixed.plip_status(None,"engineering",self.run,self.ref,[row])
                self.assertIsNone(result["paired_jaccard"])
                self.assertEqual((result["native"]["state"],result["native"]["contacts"]), (state,count))
            stage={"method":"NEW_PLIP","pose":"moving","status":"RESTRICTED","started":False,
                   "reason":"NO_STRICTLY_QUALIFIED_COMPLEX",
                   "input_reviews":[{"pose":"moving","started":False,"reason":"PLIP_INCOMPLETE_BACKBONE"}]}
            self.assertEqual(mixed.plip_status(None,"engineering",self.run,self.ref,[])["native"]["state"],"QUALIFICATION_UNMET")
            stage["input_reviews"][0]["reason"]="M2_PLIP_RUNTIME_UNAVAILABLE"
            with self.assertRaises(HTTPException):
                mixed.plip_status(None,"engineering",self.run,self.ref,[])
            stage.update(started=True, reason="START_WITHOUT_QUALIFIED_RESULT")
            with self.assertRaises(HTTPException):
                mixed.plip_status(None,"engineering",self.run,self.ref,[])
            stage.update(reason="WORKER_FAILED",input_reviews=[])
            self.assertEqual(mixed.plip_status(None,"engineering",self.run,self.ref,[])["native"]["state"],"FAILED")
            stage["reason"]="DIFFERENT_FAILURE"
            with self.assertRaises(HTTPException):
                mixed.plip_status(None,"engineering",self.run,self.ref,[])

    @unittest.skipUnless(os.getenv("ASSIGN_DUAL_REPORT_FIXTURE_OUTPUT"),"Explicit isolated export directory required")
    def test_eight_real_documents_from_same_fixture(self):
        target=Path(os.environ["ASSIGN_DUAL_REPORT_FIXTURE_OUTPUT"])
        target.mkdir(parents=True,exist_ok=False)
        case,pairs=self.case()
        frozen=outputs.encode(case)
        h=self.put(frozen)
        specs=outputs.figures.build(case,pairs,[])
        with patch.object(outputs,"get_blob",side_effect=self.blobs.__getitem__), patch.object(outputs,"put_blob",side_effect=self.put):
            figures,files=outputs.render_exports(case,h,pairs,specs)
            meta={"snapshot_sha256":h,"figures":figures,"reports":files}
            pack=outputs.package(meta)
        manifest={}
        with zipfile.ZipFile(io.BytesIO(pack)) as archive:
            self.assertEqual(archive.read("evidence/snapshot.json"),frozen)
            for lang in ("en","zh"):
                for kind in ("summary","archive"):
                    for fmt in ("html","pdf"):
                        data=archive.read(f"reports/{lang}/{kind}.{fmt}")
                        self.assertEqual(hashlib.sha256(data).hexdigest(),files[lang][kind][fmt])
                        if fmt=="html":
                            for token in ("POCKET","GLOBAL","EMPTY_POSITIVE_UNION","∅" if kind=="archive" else "3.5",h):
                                self.assertIn(token,data.decode())
                        else:
                            self.assertTrue(data.startswith(b"%PDF"))
                        name=f"{lang}-{kind}.{fmt}"
                        (target/name).write_bytes(data)
                        manifest[name]=dict(bytes=len(data),sha256=files[lang][kind][fmt])
        (target/"fixture-evidence.zip").write_bytes(pack)
        (target/"fixture-files.json").write_bytes(outputs.encode({"scope":"ENGINEERING_FIXTURE","snapshot_sha256":h,"files":manifest}))
