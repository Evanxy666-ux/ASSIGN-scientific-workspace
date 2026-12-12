"""User-initiated, study-scoped Agent service with durable checkpoints and no unattended dispatch."""
from concurrent.futures import ThreadPoolExecutor
import threading
import re
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import Field, StrictBool
from psycopg.types.json import Jsonb

from . import cny_ledger, research_management, local_byok_authority
from . import unified_assistant_actions as actions
from . import unified_assistant_decision as decision
from . import unified_assistant_tools as tools
from ..providers.openai_compatible import HttpxOpenAITransport
from .models import StrictModel
from .security import COOKIE
from ..providers import deepseek_official as official
from ..providers.base import scrub_text
from ..scientific.contracts import digest

from .unified_assistant_store import ROOT, ACTIVE, load, patch, serial


def command_key(request):
    key = request.headers.get("idempotency-key", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,120}", key):
        raise HTTPException(422, "IDEMPOTENCY_KEY_REQUIRED")
    return key


def call_provider(resolve,body,invocation):
    transport=HttpxOpenAITransport(resolve)
    return transport.send(endpoint=official.ENDPOINT,credential_reference=official.CREDENTIAL_REFERENCE,
                          body=body,request_id=invocation,timeout_seconds=45)


class Start(StrictModel):
    objective:str=Field(min_length=2,max_length=1200)
    allow_local_action:StrictBool=False


def create(c,rid,body,key,ready):
    research_management.lookup(c,rid)
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("assistant-study:"+str(rid),))
    old=c.execute("SELECT id,objective,allow_local_action FROM assistant_run WHERE study_id=%s AND idempotency_key=%s",(rid,key)).fetchone()
    if old:
        if old["objective"]!=body.objective or old["allow_local_action"]!=body.allow_local_action:
            raise HTTPException(409,"ASSISTANT_IDEMPOTENCY_CONFLICT")
        return load(c,rid,old["id"]),False
    if decision.SECRET.search(body.objective) or scrub_text(body.objective)!=body.objective:
        raise HTTPException(422,"ASSISTANT_OBJECTIVE_CONTAINS_PRIVATE_DATA")
    local_byok_authority.admit(c,rid,body.objective,body.allow_local_action,ready)
    summary=tools.preload(c,rid)
    first=decision.request_body({"checkpoint":0,"allow_local_action":body.allow_local_action,"side_effects_used":0,
                                 "actual_observations":[],"objective":body.objective,"platform_preload":summary})
    _,_,_,upper=cny_ledger.wire_bounds(first,"RESEARCH_ASSISTANT")
    if upper>cny_ledger.summary(c)["remaining_micro_cny"]:
        raise HTTPException(409,"DEEPSEEK_CNY_CAP_EXCEEDED")
    aid=uuid4()
    c.execute("INSERT INTO assistant_run(id,study_id,objective,allow_local_action,status,idempotency_key,platform_preload_json,dataset_version) "
              "VALUES(%s,%s,%s,%s,'READY',%s,%s,'live')",(aid,rid,body.objective,body.allow_local_action,key,Jsonb(summary)))
    return load(c,rid,aid),True


def exposed_args(args,target):
    return {**{k:v for k,v in args.items() if k not in ("reason","target","claims","limitations")},**(target or {})}


def resolve_target(state,name,tag):
    available=decision.targets(state)
    if not isinstance(tag,str) or tag not in available:
        raise HTTPException(409,"ASSISTANT_TARGET_NOT_OBSERVED")
    key="job_id" if name=="recover_interrupted_registration" else "left_pose_id"
    options=[v for v in available.values() if key in v]
    target=available[tag]
    if target not in options:
        raise HTTPException(409,"ASSISTANT_TARGET_KIND_MISMATCH")
    if len(options)>1:
        # Selection belongs to the researcher's objective rather than arbitrary model tie-breaking.
        def specified(v):
            if key=="job_id":
                return v["job_id"] in state["objective"]
            exact=all(v.get(side) and v[side] in state["objective"] for side in ("left_pose_id","right_pose_id"))
            labels=all(v.get(side) and str(v[side]) in state["objective"] for side in ("left","right"))
            return exact or labels
        matches=[x for x in options if specified(x)]
        if len(matches)!=1 or matches[0]!=target:
            raise HTTPException(409,"ASSISTANT_AMBIGUOUS_TARGET")
    return target


class Runner:
    def __init__(self,db,vault,provider=None):
        self.db,self.vault,self.provider=db,vault,provider
        self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix="assign-assistant")
        self.lock=threading.Lock()
        self.inflight=set()

    def schedule(self,rid,aid,sid):
        with self.lock:
            if aid in self.inflight:
                return
            self.inflight.add(aid)
        def work():
            try:
                self.drive(rid,aid,sid)
            finally:
                with self.lock:
                    self.inflight.discard(aid)
        self.pool.submit(work)

    def recover_interrupted(self):
        # A restart never automatically submits a model call or a scientific action.
        with self.db.transaction() as c:
            pending=c.execute("SELECT r.id,r.study_id,c.id AS call_id FROM assistant_run r LEFT JOIN cny_provider_call c "
                "ON c.run_or_generation_id=r.id AND c.purpose='RESEARCH_ASSISTANT' AND c.state='DISPATCHED' "
                "WHERE NOT r.is_archived_m23 AND r.status IN ('READY','RUNNING') FOR UPDATE OF r").fetchall()
            for entry in pending:
                state=load(c,entry["study_id"],entry["id"])
                status="BLOCKED";reason="ASSISTANT_RESTART_BEFORE_NEXT_STEP"
                if entry["call_id"]:
                    cny_ledger.settle(c,entry["call_id"],reason="PROCESS_RESTART_AFTER_DISPATCH_INTENT")
                    status,reason="RECONCILE","ASSISTANT_UNKNOWN_DISPATCH"
                elif (state["action_audit"] or {}).get("pending"):
                    status,reason="RECONCILE","ASSISTANT_VERIFY_EXISTING_ACTION"
                patch(c,state,status=status,reason=reason)

    def shutdown(self):
        self.pool.shutdown(wait=True,cancel_futures=False)

    def stop(self,rid,aid):
        with self.db.transaction() as c:
            st=load(c,rid,aid,True)
            if not st["is_archived_m23"] and st["status"] in ACTIVE:
                audit={**st["action_audit"],"cancel_requested":True}
                if st["status"]=="READY":
                    patch(c,st,status="CANCELLED",reason="CANCELLED_BY_USER",action_audit=audit)
                else:
                    patch(c,st,reason="CANCEL_REQUESTED",action_audit=audit)
            return serial(c,st)

    def stopped(self,c,st):
        if st["status"] not in ACTIVE:return True
        if st["action_audit"].get("cancel_requested"):
            patch(c,st,status="CANCELLED",reason="CANCELLED_BY_USER")
            return True
        return False

    def set_error(self,rid,aid,code,status):
        with self.db.transaction() as c:
            st=load(c,rid,aid,True)
            if st["status"] in ACTIVE:
                if st["action_audit"].get("pending"):status="RECONCILE"
                patch(c,st,status=status,reason=code)

    def drive(self,rid,aid,sid):
        try:
            for _ in range(decision.MAX_CALLS):
                with self.db.transaction() as c:
                    st=load(c,rid,aid,True)
                    if self.stopped(c,st):return
                    if st["checkpoint"]>=decision.MAX_CALLS:break
                    key=self.vault.acquire(sid)
                    body=decision.request_body(st)
                    seq=st["checkpoint"]+1
                    invocation=cny_ledger.reserve(c,purpose="RESEARCH_ASSISTANT",study_id=rid,run_or_generation_id=aid,step_key=str(seq),body=body)
                    patch(c,st,status="RUNNING",checkpoint=seq)
                try:
                    answer=(self.provider(body,str(invocation)) if self.provider else call_provider(lambda ref:key if ref==official.CREDENTIAL_REFERENCE else None,body,str(invocation)))
                    if not isinstance(answer,dict):raise ValueError("ASSISTANT_INVALID_PROVIDER_RESPONSE")
                except Exception:
                    with self.db.transaction() as c:
                        st=load(c,rid,aid,True)
                        cny_ledger.settle(c,invocation,reason="PROVIDER_RESPONSE_UNKNOWN")
                        patch(c,st,status="RECONCILE",reason="ASSISTANT_UNKNOWN_DISPATCH")
                    return
                finally:
                    key=None
                with self.db.transaction() as c:
                    st=load(c,rid,aid,True)
                    shape=decision.response_shape(answer)
                    receipt={"step":seq,"call_id":str(invocation),**shape}
                    prior=st["action_audit"].get("response_receipts",[])
                    patch(c,st,action_audit={**st["action_audit"],"response_receipts":[*prior,receipt]})
                    finish=shape["finish_reason"]
                    money=cny_ledger.settle(c,invocation,model=answer.get("model"),usage=answer.get("usage"),
                        response_sha256=digest(answer),reason="RESPONSE_TRUNCATED" if finish=="length" else None)
                    if money["state"]!="ACCOUNTED":
                        patch(c,st,status="RECONCILE",reason="ASSISTANT_RESPONSE_TRUNCATED" if finish=="length" else money["state"])
                        return
                    if self.stopped(c,st):return
                    try:
                        name,args=decision.select(answer,body)
                        target=resolve_target(st,name,args["target"]) if name in decision.WRITES else None
                        action={"origin":"model","tool":name,"arguments":exposed_args(args,target),
                                "reason":args["reason"],"call_id":str(invocation),"step":seq}
                        patch(c,st,model_selected_tools=[*st["model_selected_tools"],action])
                        if name=="finish":
                            receipt["selection_counts"]=decision.selection_counts(args,body)
                            patch(c,st,action_audit={**st["action_audit"],"response_receipts":[*prior,receipt]})
                            final=decision.judgment(args,st,body,dispatch_step=seq)
                            if st["side_effects_used"] and not st["action_audit"].get("readback_verified"):
                                raise HTTPException(409,"ASSISTANT_ACTION_READBACK_REQUIRED")
                            patch(c,st,status="COMPLETE",reason=None,final_judgment=final)
                            return
                    except HTTPException as exc:
                        code=str(exc.detail)
                        prior_reason=st["reason"]
                        receipt["rejection"]=code
                        patch(c,st,action_audit={**st["action_audit"],"response_receipts":[*prior,receipt]})
                        if code=="ASSISTANT_AMBIGUOUS_TARGET":
                            patch(c,st,status="AWAIT_HUMAN",reason=code,action_audit={**st["action_audit"],"target_options":list(decision.targets(st).values())})
                        elif code==prior_reason:
                            # This branch has already received this correction without a new observation.
                            patch(c,st,status="BLOCKED",reason=code)
                        else:
                            patch(c,st,status="READY",reason=code)
                        if st["status"]!="READY":return
                        continue
                if name in decision.WRITES:self.local_action(rid,aid,name,args,target)
                else:
                    result = (tools.cloud_observation(self.db, rid, aid, name, st, args)
                              if name in tools.M3_TOOLS else tools.observed(self.db, rid, name))
                    with self.db.transaction() as c:
                        st=load(c,rid,aid,True)
                        if self.stopped(c,st):return
                        patch(c,st,status="READY",reason=None,actual_observations=[*st["actual_observations"],result])
            self.set_error(rid,aid,"ASSISTANT_STEP_LIMIT","BLOCKED")
        except HTTPException as exc:
            self.set_error(rid,aid,str(exc.detail),"BLOCKED")
        except Exception:
            # Never persist driver messages, request payloads, local paths, or credentials.
            self.set_error(rid,aid,"ASSISTANT_CHECKPOINT_REVIEW_REQUIRED","RECONCILE")

    def local_action(self,rid,aid,name,args,target):
        with self.db.transaction() as c:
            st=load(c,rid,aid,True)
            if self.stopped(c,st):return
            local_byok_authority.verify_action(st,rid)
            if name=="recover_interrupted_registration":out=actions.recover(c,rid,UUID(target["job_id"]))
            else:
                if args["method"]!="HEAVY_ATOM_DISTANCE":raise HTTPException(403,"ASSISTANT_METHOD_NOT_AUTHORIZED")
                out=actions.ensure(c,rid,target,args["threshold"],True)
            if out["effect"]=="REUSED":
                obs={"tool":name,"origin":"model","job_id":out["job_id"],"evidence":out["evidence"],"summary":"已复用相同配对和阈值。"}
                patch(c,st,status="READY",reason=None,actual_observations=[*st["actual_observations"],obs])
                return
            audit={**st["action_audit"],"action":name,"job_id":out["job_id"],"effect":out["effect"],"pending":True,
                   "binding":target,"reason":args["reason"]}
            patch(c,st,side_effects_used=1,action_audit=audit)
        if out["needs_worker"]:
            actions.jobs.run(self.db,rid,UUID(out["job_id"]))
        with self.db.transaction() as c:
            st=load(c,rid,aid,True)
            verified=actions.readback(c,rid,out)
            observation={"tool":"readback","origin":"platform_after_model_action","job_id":out["job_id"],"evidence":verified,
                         "summary":"已核对同一任务的持久化结果和原件哈希。"}
            patch(c,st,status="READY",reason=None,actual_observations=[*st["actual_observations"],observation],
                  action_audit={**st["action_audit"],"pending":False,"readback_verified":True})


def router(db,runner):
    api=APIRouter(prefix=ROOT)
    @api.get("")
    def index(rid:UUID,request:Request):
        with db.transaction() as c:
            research_management.lookup(c,rid)
            rows=c.execute("SELECT id::text,study_id::text,objective,status,reason,is_archived_m23,provenance_badge,dataset_version,updated_at "
                           "FROM assistant_run WHERE study_id=%s ORDER BY created_at DESC,id DESC",(rid,)).fetchall()
            return {"enabled":True,"auth_mode":"local-byok","provider_ready":runner.vault.status(request.cookies.get(COOKIE))["configured"],
                    "cny_budget":cny_ledger.summary(c),"active_run_id":next((r["id"] for r in rows if r["status"] in ACTIVE),None),"runs":rows}
    @api.post("/runs")
    def start(rid:UUID,request:Request,body:Start):
        sid=request.cookies.get(COOKIE)
        with db.transaction() as c:
            st,created=create(c,rid,body,command_key(request),runner.vault.status(sid)["configured"])
            doc=serial(c,st)
        if created:runner.schedule(rid,st["id"],sid)
        return {**doc,"submission_kind":"created" if created else "reused"}
    @api.get("/runs/{aid}")
    def detail(rid:UUID,aid:UUID):
        with db.transaction() as c:
            return serial(c,load(c,rid,aid))
    @api.post("/runs/{aid}/cancel")
    def cancel(rid:UUID,aid:UUID,request:Request):
        command_key(request)
        return runner.stop(rid,aid)
    @api.get("/runs/{aid}/sources/{n}/{j}")
    def source(rid:UUID,aid:UUID,n:int,j:int,view:str|None=None):
        with db.transaction() as c:
            st=load(c,rid,aid)
            if st["is_archived_m23"]:
                from . import archived_provenance
                return archived_provenance.resolve(st,n,j,view=view) if view else archived_provenance.resolve(st,n,j)
            obs=st["actual_observations"]
            if not 0<=n<len(obs) or not 0<=j<len(obs[n].get("evidence",[])):raise HTTPException(404,"ASSISTANT_EVIDENCE_UNKNOWN")
            url=obs[n]["evidence"][j].get("href") or ""
            u=urlsplit(url);query=parse_qs(u.query)
            api_scope=u.path.startswith("/api/v1/researches/"+str(rid)+"/")
            if u.scheme or u.netloc or not u.path.startswith("/") or "\\" in u.path or not (api_scope or query.get("study")==[str(rid)]):
                raise HTTPException(409,"ASSISTANT_EVIDENCE_OUT_OF_SCOPE")
            if view=="comparison":
                item=obs[n]["evidence"][j]
                if u.path!="/binding-predictions" or query.get("bpTab")!=["residues"] or query.get("bpMethod")!=[actions.jobs.science.DISTANCE]:
                    raise HTTPException(409,"ASSISTANT_COMPARISON_SOURCE_REQUIRED")
                ticket=item.get("comparison_ticket") or {}
                raw=tools.live_pair(c,rid,query)
                if not raw or raw["id"]!=ticket.get("id") or raw["artifact_hash"]!=ticket.get("artifact_hash"):
                    raise HTTPException(409,"ASSISTANT_COMPARISON_SOURCE_DRIFT")
                doc=tools.decode_artifact(raw,rid)
                tools.validate_pair_identity(doc,raw)
                return {"study_id":str(rid),"run_id":str(aid),"dataset_version":st["dataset_version"],"archived":False,
                        "provenance_badge":st["provenance_badge"] or "当前研究","provenance_source":st["provenance_source"],"document":doc,"ticket":ticket}
            if not api_scope:
                query["fromAssistantRun"]=[str(aid)]
                url=urlunsplit(("","",u.path,urlencode(query,doseq=True),""))
            return RedirectResponse(url,status_code=303)
    return api
