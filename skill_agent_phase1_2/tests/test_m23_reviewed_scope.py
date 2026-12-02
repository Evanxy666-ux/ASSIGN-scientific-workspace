"""Source version, remedy lineage and expiry are independent of provider availability."""
from datetime import datetime,timezone,timedelta
from urllib.parse import urlsplit
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from skill_agent_phase1_2.backend import m23_reviewed_scope as sc,m23_reviewed_setup as setup

R="761ff0b8-6a29-4264-975d-6e09e13afef4"
P="678e058f-19fe-4ab1-aa64-36d41919ccac"
RUN="20b799fb-1c0b-4d8b-b99a-31b3bcae6713"


def registry():
    return {"environment":"candidate","origin":"http://127.0.0.1:39770","studies":{"ror1":R,"p2y14r":P},
            "views":{v:{"dataset_version":n*64,"reader_origin":f"http://127.0.0.1:{port}"} for v,n,port in (("before","1",39774),("after","2",39775))}}


def args():
    start=datetime.now(timezone.utc)
    return registry(),"3"*64,{"verified_at":(start-timedelta(seconds=3)).isoformat(),"sha256":"4"*64},"5"*40,start.isoformat()


def test_shared_failure_can_remedy_unstarted_studies_without_new_budget():
    a=args()
    main=setup.prepare(*a)
    repair=lambda v,r:dict(view=v,research_id=r,trigger_view="after",trigger_research_id=P,failed_run=RUN,defect_sha256="8"*64,review_sha256="9"*64)
    g=setup.prepare(*a[:3],"6"*40,a[4],main=(main,"7"*64),repairs=[repair("before",R),repair("before",P),repair("after",P)])
    assert g["budget"]==sc.BUDGET and g["expires_at"]==main["expires_at"] and g["approved_at"]==main["approved_at"]
    assert {x["failed_run"] for x in g["remediation"]}=={RUN}
    assert sc._eligible(g,a[0])==sc._eligible(main,a[0])


def test_remedy_rejects_wrong_scope_and_stale_grant():
    a=args();main=setup.prepare(*a)
    bad=dict(view="after",research_id=R,trigger_view="after",trigger_research_id=P,failed_run=RUN,defect_sha256="8"*64,review_sha256="9"*64)
    with pytest.raises(ValueError,match="INVALID_REMEDIATION_TARGETS"):
        setup.prepare(*a[:3],"6"*40,a[4],main=(main,"7"*64),repairs=[bad])
    bad.update(view="before")
    expired=dict(main,expires_at=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat())
    with pytest.raises(ValueError,match="MAIN_WINDOW_EXPIRED"):
        setup.prepare(*a[:3],"6"*40,a[4],main=(expired,"7"*64),repairs=[bad])


def test_study_and_version_source_links(monkeypatch):
    reg=registry();monkeypatch.setattr(sc,"_registry",lambda _: (reg,"1"*64))
    for view,port in (("before",39774),("after",39775)):
        assert urlsplit(sc.source_destination(None,P,view,"/binding-predictions?study="+P+"&bpTab=residues")).port==port
    for href in ("https://example.com","/binding-predictions?study="+R,
                 "/binding-predictions?study="+P+"&url=file","/api/v1/researches/"+R+"/cpu/poses","//127.0.0.1:20770/"):
        with pytest.raises(HTTPException):sc.source_destination(None,P,"after",href)
    with pytest.raises(HTTPException):sc.source_destination(None,R,"after","/binding-predictions?study="+R)


def test_response_reader_does_not_relay_sessions(monkeypatch):
    from fastapi import FastAPI,Request,Response
    from fastapi.testclient import TestClient
    from skill_agent_phase1_2.backend.m23_reviewed_reader import reader_app
    reg=registry();reg["views"]["after"]["database"]="assign_reviewed_after";monkeypatch.setattr(sc,"_registry",lambda _: (reg,"1"*64))
    native=FastAPI();native.state.settings=SimpleNamespace(origin=reg["views"]["after"]["reader_origin"],dsn="postgresql://local@127.0.0.1:39772/assign_reviewed_after",instance_mode="local-review")
    @native.get("/api/v1/session")
    def initialize(response:Response):
        response.set_cookie("session","synthetic-reader");return {"fixture":True}
    @native.get("/api/v1/researches")
    def studies(request:Request,response:Response):
        assert request.cookies.get("session")=="synthetic-reader" and not request.headers.get("authorization")
        response.set_cookie("untrusted","test-only")
        return {"items":[{"id":P},{"id":R}]}
    mux=reader_app(native,"after","candidate")
    client=TestClient(mux,base_url=native.state.settings.origin,client=("127.0.0.1",10111))
    response=client.get("/api/v1/researches",headers={"cookie":"session=synthetic-browser","authorization":"synthetic"})
    assert response.status_code==200 and response.json()=={"items":[{"id":P}]} and not response.headers.get("set-cookie")
    assert response.headers["x-assign-dataset-version"]=="2"*64
    assert client.post("/api/v1/researches").status_code==405
    assert client.get("/api/v1/researches/"+R).status_code==404
