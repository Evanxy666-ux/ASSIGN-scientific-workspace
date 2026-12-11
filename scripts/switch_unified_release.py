"""Fenced promotion or dual-version rollback. No database-restore operation is available here."""
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
import argparse,datetime,hashlib,json,msvcrt,os,shutil,subprocess,sys,time,uuid
import psycopg
from psycopg.rows import dict_row
from unified_ops_protection import D,ACCEPT,QA,OLD,USER,hash_file,put,read,require,now,load,lib
from unified_ops_replica import verified_proof
from stage_unified_release import check_receipts,git,verify_web_api_binding
PWSH=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
POINTER=D/"Open-ASSIGN.cmd"; HOLD=b"@echo off\r\necho ASSIGN update in progress. Please reopen shortly.\r\nexit /b 3\r\n"
def ms(t):return round((time.monotonic()-t)*1000)
def write_pointer(data):
    p=POINTER.with_name("Open-ASSIGN."+uuid.uuid4().hex+".tmp")
    with p.open("xb") as f:f.write(data);f.flush();os.fsync(f.fileno())
    os.replace(p,POINTER);require(POINTER.read_bytes()==data,"Pointer installation failed")
def db():
    c=psycopg.connect(host="127.0.0.1",port=20872,user=USER,dbname="assign_unified",connect_timeout=4,options="-c timezone=UTC -c statement_timeout=60000")
    require(Path(c.execute("SELECT current_setting('data_directory')").fetchone()[0]).resolve()==(D/"runtime/postgres/data").resolve(),"Unexpected production database");c.commit();return c
def stop(c,sha,obs,drain,allow_missing=False):
    fence=drain.begin_drain(c)
    require(not any(drain.active_work(c).values()),"Application in flight")
    cur=obs.snapshot();require(cur["status"]=="PASS","Science task or request in flight")
    for sql in ("select count(*) from assistant_run where status in ('READY','RUNNING') and not is_archived_m23","select count(*) from cny_provider_call where state='DISPATCHED'"):
        require(c.execute(sql).fetchone()[0]==0,"Active model invocation or assistant Run")
    env=dict(os.environ,ASSIGN_CUTOVER_DRAIN="held")
    subprocess.run([str(PWSH),"-NoProfile","-NonInteractive","-File",str(Path(__file__).with_name("stop-owned-formal-roles.ps1")),"-ExpectedSha",sha]+(["-AllowMissing"] if allow_missing else []),env=env,check=True,timeout=100)
    return {"fence":fence,"quiescence_sha256":cur["second_digest"]}
def attest(sha,mh):
    repo=D/"releases"/sha
    for role in ("Web","Api"):
        r=read(D/"runtime/service"/(role+".json"))
        require(Path(r["repo"]).resolve()==repo.resolve() and r["m2_manifest"]==mh and r["port"]=={"Web":20770,"Api":20771}[role],"actual role not bound to requested release")
    subprocess.run([str(PWSH),"-NoProfile","-NonInteractive","-File",str(repo/"scripts/unified-open.ps1"),"-Action","Verify","-WorkspaceRoot",str(D),"-M2RuntimeHash",mh,"-SettingsFile",str(D/"runtime/local-science.json")],check=True,timeout=40,stdout=subprocess.DEVNULL)
def launch():
    subprocess.run([str(Path(os.environ["SystemRoot"])/"System32/cmd.exe"),"/d","/c",str(POINTER)],check=True,timeout=110,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL)
def prepare_evidence(s,staged):
    require(s["old"]==OLD and staged.resolve()==(ACCEPT/("release-"+s["new"])/"RELEASE_STAGED.json").resolve(),"staged receipt path mismatch")
    proof,meta=verified_proof(s["protection"]);require(hash_file(Path(s["protection"]))==s["protection_sha256"],"protection evidence changed")
    require(hash_file(Path(s["isolation_evidence"]))==s["isolation_sha256"],"isolation index changed")
    check_receipts(s["isolation_evidence"],("V1","V3A","V5","V6"),s["new"],"isolation")
    for side in ("old","new"):
        require(hash_file(staged.parent/(side+".cmd"))==s[side+"_pointer"],"staged launcher mismatch")
        require(hash_file(D/"runtime/m2-releases"/(s[side+"_manifest"]+".json"))==s[side+"_manifest"],"manifest mismatch")
    repo=D/"releases"/s["new"]
    require(git(repo,"rev-parse","HEAD")==s["new"] and git(repo,"rev-parse","HEAD^{tree}")==s["git_tree"] and not git(repo,"status","--porcelain","--untracked-files=no"),"release checkout changed")
    require((repo/"skill_agent_phase1_2/web/.next/BUILD_ID").read_text().strip()==s["build_id"],"installed web build changed")
    web=repo/"skill_agent_phase1_2/web"
    require(hash_file(web/".next/routes-manifest.json")==s["routes_sha256"],"installed API binding changed")
    verify_web_api_binding(web,20771)
    return proof
def choose_route(mode, directory, manifest, pointer):
    require(mode in ("publish", "rollback"), "unknown formal release operation")
    src, dst = ("new", "old") if mode == "rollback" else ("old", "new")
    origin, end = directory / (src + ".cmd"), directory / (dst + ".cmd")
    require(pointer.read_bytes() == origin.read_bytes(), "unexpected active pointer; see existing operation journal")
    return src, dst, origin, end, manifest[dst]

def install_route(route, restart, check_target):
    require(POINTER.read_bytes() == HOLD, "formal launcher lock is not installed")
    _src, _dst, _origin, end, target = route
    start = time.monotonic()
    write_pointer(end.read_bytes())
    pointer_switch_ms = ms(start)
    start = time.monotonic()
    restart()
    check_target(target)
    return {"pointer_switch_ms": pointer_switch_ms, "ready_probe_ms": ms(start)}

def operation(mode,staged,*,prepare=prepare_evidence,restart=launch,after_drain=None,observer=None):
    s=read(staged);proof=prepare(s,staged)
    route=choose_route(mode,staged.parent,s,POINTER)
    src,dst,origin,end,_target=route
    attest(s[src],s[src+"_manifest"])
    with db() as c:
        c.execute("set transaction isolation level repeatable read read only")
        t,baseline=lib.inventory(c);c.commit()
    first_publish=mode=="publish" and not any(read(x).get("status")=="PASS" for x in staged.parent.glob("publish-*/SWITCH.json"))
    if first_publish:
        original=read(proof/"databases/20872/assign_unified/tables.json")
        require(all(t.get(k)==v for k,v in original.items()),"live scientific rows have changed since the restored protection point")
    for tab in ("assign_extension_migrations","assistant_run","cny_provider_call","cny_provider_ledger","cny_unknown_fence"):require(tab in t,"install migration and reviewed archive first")
    with db() as c:
        require(c.execute("select count(*) from assistant_run where is_archived_m23 and status='COMPLETE'").fetchone()[0]==7,"missing reviewed provenance rows")
    for side in (src,dst):require((D/"releases"/s[side]).is_dir(),"release path missing")
    sys.path.insert(0,str(D/"releases"/s[src]))
    os.environ.update(ASSIGN_INSTANCE_DATA_ROOT=str(D/"runtime/artifacts"),ASSIGN_INSTANCE_MODE="local-review",ASSIGN_DISCOVERY_RECOVER_ON_START="0")
    from skill_agent_phase1_2.backend import app_drain
    obs=observer if observer is not None else load("formal_observer",QA/"m22/formal-registration-42447e39/registration-observer.py")
    op=staged.parent/(mode+"-"+datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"));op.mkdir()
    report=dict(operation=mode,source=s[src],target=s[dst],began=now(),status="IN_PROGRESS")
    try:
        with db() as c:
            start=time.monotonic()
            # Fence BEFORE changing the Explorer launcher. A refused drain keeps the original pointer.
            app_drain.begin_drain(c)
            write_pointer(HOLD)
            report["prestop_fence"]=stop(c,s[src],obs,app_drain);report["service_stop_ms"]=ms(start)
            # Preserve owner receipts. As both proved process trees are now gone the files are stale.
            for role in ("Api","Web"):
                rec=D/"runtime/service"/(role+".json")
                require(Path(read(rec)["repo"]).resolve()==(D/"releases"/s[src]).resolve(),"stale role record owner changed")
                shutil.copy2(rec,op/(role+".json"))
            if mode == "publish" and after_drain is not None:
                report["additive_extension"] = after_drain(c)
            c.commit()
        report.update(install_route(route,restart,lambda target:attest(target,s[dst+"_manifest"])))
        with db() as c:
            c.execute("set transaction isolation level repeatable read read only");_,after=lib.inventory(c)
        diff={k:sum((Counter(hashes)-Counter(after.get(k,[]))).values()) for k,hashes in baseline.items()}
        require(not any(diff.values()),"previous row absent or changed after switch")
        report.update(status="PASS",post_rollback_data_check={"tables":len(baseline),"rows":sum(len(x) for x in baseline.values()),"missing_or_changed":0,"database_restore_operations":0})
    except BaseException as exc:
        # Preserve a safe original pointer if the switch has not reached its target.
        # Mixed/unknown process ownership is never killed by a catch handler.
        report.update(status="BLOCKED",stage_error=type(exc).__name__)
        if POINTER.read_bytes()==HOLD:
            write_pointer(origin.read_bytes())
            # The discovered owner can be partially stopped. The ordinary start path
            # verifies surviving roles, and refuses any unknown process.
            try:
                restart();attest(s[src],s[src+"_manifest"]);report["previous_service_restored"]=True
            except Exception as recovery:report["previous_service_restore_error"]=type(recovery).__name__
        elif POINTER.read_bytes()==end.read_bytes():
            try:
                with db() as c:
                    app_drain.begin_drain(c);write_pointer(HOLD)
                    stop(c,s[dst],obs,app_drain,allow_missing=True);c.commit()
                write_pointer(origin.read_bytes());restart();attest(s[src],s[src+"_manifest"])
                report["previous_service_restored"]=True
            except Exception as recovery:
                report["previous_service_restore_error"]=type(recovery).__name__
                if POINTER.read_bytes()==HOLD:write_pointer(origin.read_bytes())
        raise
    finally:
        report["ended"]=now();put(op/"SWITCH.json",report);print(op/"SWITCH.json",flush=True)
if __name__=="__main__":
    a=argparse.ArgumentParser(description=__doc__);a.add_argument("action",choices=["publish","rollback"]);a.add_argument("--staged",required=True,type=Path);args=a.parse_args()
    lock=ACCEPT/"official-cutover.lock"
    with lock.open("a+b") as f:
        f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        try:operation(args.action,args.staged)
        finally:f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
