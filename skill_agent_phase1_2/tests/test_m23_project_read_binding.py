from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from skill_agent_phase1_2.backend import m23_project_agent as agent
from skill_agent_phase1_2.backend import m23_project_read_binding as gate


@pytest.fixture
def installed(monkeypatch):
    scope_pin, grant_pin, approval_pin = "2"*64, "3"*64, "4"*64
    settings = SimpleNamespace(origin="http://127.0.0.1:43770",api_host="127.0.0.1:43771")
    studies={s:str(uuid4()) for s in ("ror1","p2y14r")}
    records=[dict(study_id=studies[name],view=view,dataset_version=version,run_id=str(uuid4()),
                  status="COMPLETE",calls=n)
             for name,view,version,n in (("ror1","project_progress","a"*64,2),("p2y14r","project_recovery","b"*64,7))]
    original=dict(campaign="family.7",family="family",mode="candidate",studies=studies,
                  inputs={"scope_p_sha256":scope_pin},
                  track_sites={"P":dict(release_sha="7"*40,science_pg_port=43772,
                                         origin=settings.origin, api_host=settings.api_host)},
                  cases=[dict(track="P",study=name,view=r["view"],dataset_version=r["dataset_version"])
                         for name,r in zip(studies,records)])
    binding=dict(schema="assign.project.completed-run-binding.v1",decision="HISTORY_ONLY",campaign="family.7",
                 original_grant_sha256=grant_pin,original_approval_sha256=approval_pin,original_release_sha="7"*40,
                 release_sha="8"*40,web_build_id="fallback",source_scope_sha256=scope_pin,
                 completed_runs=deepcopy(records),limits={"new_runs":0,"scientific_writes":0,"model_calls":0})
    docs={"ASSIGN_M23_PROJECT_READ_BINDING":(binding,"5"*64),
          "ASSIGN_M23_AB_GRANT":(original,grant_pin),"ASSIGN_M23_AB_OPERATOR_APPROVAL":(
              dict(version="assign.m23.ab-activation.v4",family="family",mode="candidate", decision="APPROVED",
                   campaign="family.7",grant_sha256=grant_pin),approval_pin)}
    monkeypatch.setattr(gate,"read_pinned",lambda key:docs[key])
    for key,val in {"ASSIGN_M23_PROJECT_READ_BINDING_FILE":"fixture","ASSIGN_RELEASE_SHA":"8"*40,
                    "ASSIGN_M23_AB_WEB_BUILD_ID":"fallback","ASSIGN_M23_PROJECT_SCOPE_SHA256":scope_pin}.items():
        monkeypatch.setenv(key,val)
    monkeypatch.setattr(gate.science,"scope_for",lambda s,rid:next(
       ({"view":r["view"],"dataset_version":r["dataset_version"]} for r in records if r["study_id"]==rid),{}))
    @contextmanager
    def control(s,read=False):
        assert read and s is settings
        def find(sql,params):
            assert "SELECT" in sql and "INSERT" not in sql and "UPDATE" not in sql
            found=next((r for r in records if (r["run_id"],r["study_id"],grant_pin,r["view"],r["study_id"],
                  grant_pin,r["view"],r["dataset_version"],r["calls"])==params),None)
            return SimpleNamespace(fetchone=lambda:{"run_id":found["run_id"]} if found else None)
        yield SimpleNamespace(execute=find)
    monkeypatch.setattr(agent,"control",control)
    return settings,binding,records,grant_pin


def test_completed_rows_are_the_only_eligible_reopens(installed):
    settings,binding,rows,pin=installed
    for row in rows:
        grant=gate.review_admission(settings,row["study_id"],row["view"])
        assert grant==dict(grant_sha256=pin,registered_run_id=row["run_id"],may_create=False,mode="READ_ONLY_ARCHIVE")
    with pytest.raises(HTTPException):
        gate.review_admission(settings, rows[0]["study_id"],rows[1]["view"])


@pytest.mark.parametrize("change",[
    lambda b:b["limits"].update(new_runs=1),lambda b:b["limits"].update(model_calls=1),
    lambda b:b.update(original_approval_sha256="0"*64),lambda b:b.update(release_sha="0"*40),
    lambda b:b.update(web_build_id="other"),lambda b:b.update(source_scope_sha256="0"*64),
    lambda b:b["completed_runs"][0].update(run_id=str(uuid4())),lambda b:b["completed_runs"][0].update(calls=3),
    lambda b:b["completed_runs"][0].update(dataset_version="0"*64),lambda b:b["completed_runs"].pop(),
])
def test_drift_cannot_create_permissions(installed,change):
    settings,binding,rows,pin=installed;change(binding)
    with pytest.raises(HTTPException):gate.review_admission(settings,rows[0]["study_id"],rows[0]["view"])


def test_engineering_or_original_active_path_preserved(installed,monkeypatch):
    settings,binding,rows,pin=installed
    for suffix in ("FILE","SHA256"):monkeypatch.delenv("ASSIGN_M23_PROJECT_READ_BINDING_"+suffix,raising=False)
    monkeypatch.setattr(gate.grants,"authorized",lambda s,t,r,v:({},pin))
    assert gate.review_admission(settings,rows[0]["study_id"],rows[0]["view"])==dict(
        grant_sha256=pin,registered_run_id=None,may_create=True,mode="ACTIVE_GRANT")
