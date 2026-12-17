"""Isolated boundary and integration tests. Never access providers or a live study."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
import sys
from uuid import uuid4
import time
from xml.etree import ElementTree

from fastapi import HTTPException
import pytest

from skill_agent_phase1_2.backend import (
    cpu_fishing, full_loop_report, m3_cloud_jobs as jobs, scientific_playbook as assistant,
    seed_consensus as consensus, syncraft_campaign as campaign,
)
from skill_agent_phase1_2.scientific import m3_remote_boltz_runner as remote
from scripts import render_walkthrough_timelapse as edit


def test_overlay_originals_and_strict_gate():
    pins=jobs.d2_pins()
    folder=Path(remote.__file__).with_name("d2_overlay_assets")
    assert len(list(folder.glob("*.py")))==9
    for name,(size,h) in pins["files"].items():
        data=(folder/name).read_bytes()
        assert b"\r" not in data and [len(data),sha256(data).hexdigest()]==[size,h]
    info=dict(status="D2_READY",verified_files=9,asset_sha256={k:v[1] for k,v in pins["files"].items()},
              source_sha256=pins["sources"])
    p={"last_probe_json":{"d2_overlay":info}}
    assert jobs.ready_overlay(p)==info
    info["asset_sha256"]["launch_protocol_d2.py"]="0"*64
    with pytest.raises(HTTPException):
        jobs.ready_overlay(p)


def test_approval_ceiling_and_signed_deadline():
    values=dict(profile_id=uuid4(),construct_id=uuid4(),molecule_ids=[str(i) for i in range(8)],
                protocol="D2",msa_mode="FROZEN_REUSE",seeds=[17,29,43,53,71],max_plan_runtime_sec=86400)
    x=jobs.PlanInput(**values)
    assert x.max_plan_runtime_sec==86400
    for k,v in [("max_plan_runtime_sec",86401),("molecule_ids",list(map(str,range(65)))),("seeds",list(range(13)))]:
        with pytest.raises(ValueError):
            jobs.PlanInput(**{**values,k:v})
    with pytest.raises(HTTPException) as err:
        jobs.create_plan(None,None,jobs.PlanInput(**{**values,"molecule_ids":list(map(str,range(41)))}))
    assert err.value.detail=="M3_PLAN_SCOPE_INVALID"
    scope=dict(max_plan_runtime_sec=86400)
    row=dict(max_plan_runtime_sec=43200,approved_scope_json=scope,plan_sha256="0"*64)
    assert jobs.deadline_view(row)["max_plan_runtime_sec"]==43200
    row["plan_sha256"]=jobs.digest(scope)
    assert jobs.deadline_view(row)["max_plan_runtime_sec"]==86400


def test_reconcile_never_replaces_paid_attempt(monkeypatch):
    plan=dict(id=uuid4(),status="RUNNING",approved_at=1,cancel_requested_at=None,server_profile_id=uuid4())
    profile=dict(id=plan["server_profile_id"],last_probe_json=dict(status="READY"))
    monkeypatch.setattr(jobs,"plan_by_id",lambda *a,**kw:plan)
    monkeypatch.setattr(jobs,"lock_profile",lambda *a:None)
    monkeypatch.setattr(jobs,"verify_scope",lambda *a:(profile,{}))
    queries=[]
    def execute(sql,_):
        queries.append(sql)
        return SimpleNamespace(fetchone=lambda:None,fetchall=lambda:[dict(id=uuid4(),status="RECONCILE",job_kind="PREDICTION")])
    jobs.retry_plan(SimpleNamespace(execute=execute),uuid4(),plan["id"])
    assert "COLLECTING" in "".join(queries) and "attempt_id=" not in "".join(queries)


def test_cache_and_404_race(monkeypatch,tmp_path):
    p,q=[tmp_path/n for n in ("packed","expanded")]
    for folder in (p,q):
        folder.mkdir()
        for n in ("boltz2_conf.ckpt","boltz2_aff.ckpt"):
            (folder/n).touch()
    (p/"ccd.pkl").touch()
    (q/"mols").mkdir()
    monkeypatch.setenv("BOLTZ_CACHE",str(p))
    monkeypatch.setattr(remote,"SYSTEM_CACHES",(q,))
    monkeypatch.setattr(Path,"home",lambda:tmp_path)
    assert remote.resolve_boltz_cache(expanded=True)==q
    sequence=iter([404,404,200])
    monkeypatch.setattr(remote.time,"sleep",lambda n:None)
    assert remote.download_ready(lambda _:SimpleNamespace(status_code=next(sequence)),
                                 remote.MSA_SERVER+"/result/download/id").status_code==200
    assert remote.alignment_rows(">1\nAC\n>2\nAgC\n"*4200,"AC")[1::2]==["AgC"]*4096
    with pytest.raises(ValueError):remote.alignment_rows(">1\nAC\n>2\nACG","AC")


def test_slots_and_early_failure_only(monkeypatch,tmp_path):
    monkeypatch.setitem(sys.modules,"fcntl",SimpleNamespace(flock=lambda *args:None,LOCK_EX=1))
    monkeypatch.setattr(remote,"process_identity",lambda pid:dict(pid=pid,start=5,boot="boot"))
    a=remote.acquire_slot(tmp_path,[0,1],time.time()+1,tmp_path/"cancel")
    b=remote.acquire_slot(tmp_path,[0,1],time.time()+1,tmp_path/"cancel")
    assert [a[1],b[1]]==[0,1]
    remote.release_slot(a)
    remote.release_slot(b)
    assert not a[0].exists() and not b[0].exists()
    assert remote.transient_init(b"CUBLAS_STATUS_NOT_INITIALIZED")
    assert not remote.transient_init(b"sampling: cuda initialization error")
    assert not remote.transient_init(b"bad molecule")


def test_windows_and_fishing():
    assert assistant.advise_construct_window(dict(length=338))["end"]==338
    window=assistant.advise_construct_window(dict(length=976,spans=[],features=[
        dict(type="Domain",start=620,end=880,description="Protein kinase")]))
    assert window["start"]<=620<=880<=window["end"] and 200<=window["end"]-window["start"]+1<=750
    with pytest.raises(HTTPException):assistant.advise_construct_window(dict(length=900,spans=[],features=[]))
    result=cpu_fishing.protein_ranking([dict(model_pocket_identifier=f"AF-P29317-F1-{x}",score=x) for x in range(4)])
    assert result==[dict(accession="P29317",rank=1,count=4,score=0)]


def samples(n,mid="example",role="PRIMARY_TARGET",msa="m"):
    runs=[]
    distances={}
    for i in range(n):
        pid=mid+str(i)
        runs.append(dict(id=pid,adapter="BOLTZ_NATIVE_V1",molecule_id=mid,ligand_name=mid,
            pose_id=pid,result_binding="M3_CLOUD_TRANSPORT_BOUND_OUTPUT",executed_seed=i,construct_id="c",
            execution_protocol="D2",frozen_msa_sha256=msa,sequence_sha256="s",construct_role=role,
            accession="Q15391",full_inchikey=mid,affinity={"ic50_like_nm":float(i+1)},
            d2_audit={"stereo":"PASS"}))
        distances[pid]=dict(accession="Q15391",sequence_sha256="s",rows=[
            {"canonical_position":j,"states":{"4.0":"OBSERVED_CONTACT" if i<j else "CONFIRMED_NON_CONTACT"}}
            for j in (1,2,3)]+[{"canonical_position":4,"states":{"4.0":"UNKNOWN"}}])
    return runs,distances


@pytest.mark.parametrize("n,threshold,sites",[(5,3,[3]),(3,2,[2,3])])
def test_consensus_not_pseudoreplication(n,threshold,sites):
    runs,dist=samples(n)
    ref=dict(**dist["example0"],name="reference",pose_id="r")
    g,=consensus.aggregate(runs,dist,[ref],{})
    assert g["n"]==g["total"]==n and g["threshold"]==threshold and g["consensus"]==sites
    assert g["median_nm"]==threshold and g["stereo_pass"]==n and 4 not in g["evaluable"]
    assert g["references"][0]["jaccard"]==len(sites)/3
    runs.append(dict(runs[0],id="duplicate"))
    conflict,=consensus.aggregate(runs,dist,[],{})
    assert conflict["n"]==n-1 and conflict["seeds"][0]["conflict"]


def test_grouping_and_figure_provenance():
    a,da=samples(5,"parent")
    b,db=samples(5,"child")
    c,dc=samples(3,"other","OFF_TARGET")
    d,dd=samples(5,"new",msa="other")
    gs=consensus.aggregate(a+b+c+d,{**da,**db,**dc,**dd},[],{"child":"parent","new":"parent"})
    assert len(gs)==4 and [r["retention_pct"] for r in gs]==[None,100,None,None]
    for n in (5,6,7):
        for locale in ("zh","en"):
            from skill_agent_phase1_2.backend.comparison_graphics import render_png
            import struct, zlib
            sid=sha256(b"frozen snapshot").hexdigest()
            title,raw=full_loop_report.figure(dict(groups=gs,campaign=None,fishing=None,nomination=None),n,locale,sid)
            xml=ElementTree.fromstring(raw)
            assert xml.get("width")=="1400" and xml.findtext("{http://www.w3.org/2000/svg}title")==title
            expected={"snapshot_sha256":sid,"figure":n,"locale":locale}
            assert json.loads(xml.findtext("{http://www.w3.org/2000/svg}metadata"))==expected
            png=render_png(raw)
            assert struct.unpack(">II",png[16:24])==(3000,round(960*3000/1400))
            assert b"SourceSVG_SHA256\x00"+sha256(raw).hexdigest().encode() in png
            assert json.loads(zlib.decompress(png.split(b"ASSIGN_Figure\x00\x00",1)[1]))==expected


def test_campaign_arms_and_exclusions():
    assert list(Counter(a for _,a in campaign.slots(38)).values())==[12,12,8,6]
    items=[dict(id=i,full_inchikey=str(i),qc=dict(status="PASS",qed=.5,sa=2,pains=False),
                admet=dict(HIA_Hou=.5,hERG=i/10,DILI=0,CYP3A4_Veith=0)) for i in range(10)]
    items[0]["qc"]["status"]="FAIL"
    items[1]["admet"]=None
    assert campaign.shortlist(items)==list(range(2,10))


def test_edit_only_waits():
    part=dict(source="raw_segments/seg_001.webm",end=100000,
              waits=[dict(kind="gpu",start=20000,end=90000)],events=[dict(at=19000)])
    clips=list(edit.ranges(part,100))
    assert [r[2] for r in clips]==[None,"gpu",None]
    assert edit.choose_rate(135,3600)==20
    with pytest.raises(ValueError): edit.choose_rate(399,5000)
    part["events"].append(dict(at=45000))
    with pytest.raises(ValueError):list(edit.ranges(part,100))


def test_unsettled_campaign_fees_are_not_counted_as_spend():
    from skill_agent_phase1_2.backend.syncraft_campaign import campaign_costs
    slots = [dict(generation_id="a", status="FAILED"), dict(generation_id="b", status="UNKNOWN")]
    costs = [dict(run_or_generation_id=name, state=state, charged_micro_cny=value)
             for name,state,value in [("a","UNKNOWN",300), ("b","USAGE_UNKNOWN",200),
                                      ("c","ACCOUNTED",30), ("d","CANCELLED_BEFORE_SEND",200)]]
    assert campaign_costs(slots,costs)==(30,500,2)


def test_public_ccd_replays_version_bound_instance_proof():
    from skill_agent_phase1_2.backend.cpu_public_structures import instance_proof, verified_instance
    from skill_agent_phase1_2.scientific.public_structure_identity import LEGACY_REVIEW, REVIEW
    for version in [LEGACY_REVIEW, REVIEW]:
        pose = {"ligand_review_version":version,"ligand_identity":{"status":"QUALIFIED","review_version":version},
                "instance":{"model":1,"auth_chain":"B","label_chain":"X","ccd":"LIG","auth_seq_id":1},
                "artifacts":dict(coordinates="a",ccd="b",ccd_descriptor="c",instance_graph="d")}
        pose["instance_evidence_hash"]=instance_proof(pose)
        assert verified_instance(pose)
        pose["ligand_review_version"]="invalid"
        assert not verified_instance(pose)


def test_ccd_phosphate_and_carbon_stereo_in_chemistry_worker():
    import os, subprocess, sys
    from pathlib import Path
    worker=os.environ.get("ASSIGN_RDKIT_PYTHON",sys.executable)
    checks = r"""
from rdkit import Chem
from skill_agent_phase1_2.scientific.public_structure_identity import authority_identity
def descriptor(s,*other):
    return dict(full_inchikey=Chem.MolToInchiKey(Chem.MolFromSmiles(s)),smiles=[s,*other])
def reject(d,reason):
    try:authority_identity(d)
    except ValueError as exc:
        assert str(exc)==reason,exc
    else:raise AssertionError("Unqualified descriptor accepted")
s="CCOP(=O)(O)OC[C@H](F)C"
d=descriptor(s,s.replace("P","[P@]"),s.replace("P","[P@@]"))
assert authority_identity(d)["full_inchikey"]==d["full_inchikey"]
reject(descriptor(s.replace("[C@H]","C")),"CCD_STEREO_UNRESOLVED")
reject(descriptor(s,s.replace("[C@H]","[C@@H]")),"CCD_DESCRIPTOR_DISAGREEMENT")
reject(descriptor("CCOP(=O)(OC)OCCC"),"CCD_STEREO_UNRESOLVED")
reject(descriptor("CCOP(=O)([18OH])OC"),"CCD_STEREO_UNRESOLVED")
reject(descriptor("CCOP(=S)(O)OCCC"),"CCD_STEREO_UNRESOLVED")
reject(dict(d,full_inchikey="bad"),"CCD_AUTHORITY_KEY_CONFLICT")
"""
    subprocess.run([worker,"-B","-c",checks],cwd=Path(__file__).resolve().parents[2],check=True,timeout=30)


def test_weight_descriptor_compatibility_is_process_local():
    import os, subprocess, sys
    from pathlib import Path
    worker = os.environ.get("ASSIGN_RDKIT_PYTHON", sys.executable)
    checks = """
from types import SimpleNamespace
from rdkit.Chem import AllChem, Descriptors
from skill_agent_phase1_2.scientific.m3_d2_runtime import ensure_weight_descriptor
if hasattr(AllChem, "Descriptors"):
    del AllChem.Descriptors
ensure_weight_descriptor()
ensure_weight_descriptor()
assert AllChem.Descriptors is Descriptors
other = SimpleNamespace(MolWt=lambda _: 46.07)
AllChem.Descriptors = other
try:
    ensure_weight_descriptor()
except ValueError as exc:
    assert str(exc) == "M3_D2_DESCRIPTOR_MISMATCH"
else:
    raise AssertionError("conflicting descriptor was accepted")
assert AllChem.Descriptors is other
"""
    subprocess.run([worker, "-B", "-c", checks], cwd=Path(__file__).resolve().parents[2],
                   check=True, timeout=30)


def test_local_recovery_only_uses_final_rejections():
    steps = [dict(id=str(i),slot=i,generation_id=str(i),status=status,arm=arm)
             for i,(status,arm) in enumerate([("REJECTED","ARM_C"),("REJECTED","ARM_D_SIMPLIFICATION_AND_RULES"),
                ("ACCEPTED","ARM_B"),("REJECTED","ARM_C"),("FAILED","ARM_D"),("DUPLICATE","ARM_D")])]
    costs = [dict(run_or_generation_id=str(i),state="UNKNOWN" if i==3 else "ACCOUNTED",
                  charged_micro_cny=100) for i in range(len(steps))]
    before = json.dumps([steps,costs])
    assert [x["slot"] for x in campaign.rejected_slots(steps,costs)]==[1,0]
    assert campaign.campaign_costs(steps,costs)==(500,100,1)
    assert json.dumps([steps,costs])==before


def test_local_recovery_deduplicates_and_scores_only_complete_admet(monkeypatch):
    cid,version=str(uuid4()),str(uuid4())
    parent="a"*64
    camp=dict(id=cid,version_id=version,prior_keys=["old"],identity_hash=parent,total_slots=38,
              anchor_residues=[1],objective="local")
    sites=[dict(rule="RULE",atom_index=i) for i in range(10)]
    molecules={}
    def worker(req):
        if req["op"]=="edit":
            i=req["atom_index"]
            key="old" if i==0 else str(max(i,2))
            return dict(child=dict(identity=dict(full_inchikey=key)))
        assert req["op"]=="campaign_quality"
        return dict(results={k:dict(status="PASS",sdf=k,qed=0.4,sa=2,pains=False) for k in req["items"]})
    def register(conn,rid,body,source,site,edit):
        k=edit["child"]["identity"]["full_inchikey"]
        assert k not in molecules and k!="old"
        molecules[k]=dict(id=k,role="DERIVATIVE",version_id=version,name="local"+k,
            identity_hash=k*64,full_inchikey=k,parent_identity_hash=parent,smiles="C")
        return dict(status="ACCEPTED",derivative_id=k)
    def batch(conn,rid,body):
        assert body.include_derivatives and len(body.identity_hashes)==8
        ids=["HIA_Hou","hERG","DILI","CYP3A4_Veith"]+[str(i) for i in range(37)]
        return dict(results=[dict(identity_hash=k,source_sha256="b"*64,
            endpoints=[dict(endpoint_id=name,value=0.4) for name in ids]) for k in body.identity_hashes])
    monkeypatch.setattr(campaign.research,"current_candidate",lambda *args:dict(smiles="C",edit_sites=sites))
    monkeypatch.setattr(campaign.research,"chemistry",worker)
    monkeypatch.setattr(campaign,"catalog",lambda *a:molecules)
    monkeypatch.setattr(campaign,"fallback",register)
    monkeypatch.setattr(campaign,"put_blob",lambda data:sha256(data).hexdigest())
    monkeypatch.setattr(campaign.cpu_admet,"predict_batch",batch)
    eligible=[dict(slot=i,arm="ARM_C",id=str(i)) for i in range(8)]
    result=campaign.local_candidates(None,None,camp,[],eligible)
    assert len(set(result["top8"]))==result["supplemental"]==8
    assert all(len(x["admet"])==41 and x["origin"]=="LOCAL_RULE" for x in result["items"])
    molecules.clear()
    with pytest.raises(ValueError,match="INSUFFICIENT_UNIQUE_GEOMETRY"):
        campaign.local_candidates(None,None,camp,[],eligible[:-1])
