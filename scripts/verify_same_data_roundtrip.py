"""Verify both application generations against one migrated data clone and one durable marker."""
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import quote
import argparse,hashlib,json,os,shutil,socket,subprocess,sys,time,uuid
from psycopg.rows import dict_row
import httpx
from unified_ops_protection import ACCEPT,D,OLD,QA,hash_file,require,now,put,read
from unified_ops_replica import verified_proof,replica_target,private_credentials,login,APP,DB,PORT
from stage_unified_release import git,verify_web_api_binding
PORTS=(45770,45771)
def mark(target):
    with login(target) as c:
        c.row_factory=dict_row
        from skill_agent_phase1_2.backend.extension_migrations import verify_or_apply
        verify_or_apply(c)
        study=c.execute("select id from researches order by id limit 1").fetchone()["id"]
        run=uuid.uuid4();call=uuid.uuid4();fp=hashlib.sha256(str(call).encode()).hexdigest()
        c.execute("insert into assistant_run(id,study_id,objective,status,idempotency_key) values(%s,%s,'V1 isolated forward/backward compatibility fixture','COMPLETE',%s)",(run,study,str(run)))
        c.execute("""insert into cny_provider_call(id,ledger_id,purpose,study_id,run_or_generation_id,step_key,model_id,prompt_sha256,input_bound_bytes,max_output_tokens,reserved_micro_cny,charged_micro_cny,state,operation_fingerprint)
            select %s,ledger_id,'RESEARCH_ASSISTANT',%s,%s,'V1_OFFLINE','OFFLINE_FIXTURE',%s,1,1,0,0,'ACCOUNTED',%s from cny_provider_ledger""",(call,study,run,fp,fp))
        return {"run":str(run),"call":str(call)}
def lookup(target,ids):
    with login(target) as c:
        c.execute("set transaction isolation level repeatable read read only")
        values=[]
        for table,col in (("assistant_run","run"),("cny_provider_call","call")):
            statement="select encode(sha256(convert_to(row_to_json(t)::text,'UTF8')),'hex') from "+table+" t where id=%s"
            values.append(c.execute(statement,(ids[col],)).fetchone()[0])
        return values
def build(repo,sha,target):
    src=repo/"skill_agent_phase1_2/web"
    dst=target/("web-"+sha+"-"+uuid.uuid4().hex[:10])
    dst.mkdir()
    # Materialize only files tracked by this exact Git revision; never reuse partial
    # .next directories, test outputs, local credentials or an earlier build.
    tracked=subprocess.check_output(["git","-c","safe.directory="+repo.as_posix(),"-C",str(repo),"ls-tree","-rz","--name-only",sha,"skill_agent_phase1_2/web"])
    for item in tracked.split(b"\x00"):
        if not item:continue
        path=Path(item.decode("utf8"));rel=path.relative_to("skill_agent_phase1_2/web")
        origin=src/rel;dest=dst/rel
        require(origin.is_file() and origin.resolve().is_relative_to(src.resolve()),"web source escaped its checkout")
        dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(origin,dest)
        require(hash_file(dest)==hash_file(origin),"copied source changed")
    deps=Path(__file__).resolve().parents[1]/"skill_agent_phase1_2/web"
    require(hash_file(src/"package-lock.json")==hash_file(deps/"package-lock.json"),"existing dependencies do not match")
    shutil.copytree(deps/"node_modules",dst/"node_modules",symlinks=True)
    env={k:v for k,v in os.environ.items() if not k.startswith(("ASSIGN_","NEXT_PUBLIC_"))}
    env.update(ASSIGN_LOOPBACK_API_PORT="45771",NEXT_PUBLIC_ASSIGN_ACCEPTANCE_PROFILE="local-review",NEXT_TELEMETRY_DISABLED="1",npm_config_offline="true")
    subprocess.run(["node",str(dst/"node_modules/next/dist/bin/next"),"build","--webpack"],cwd=dst,env=env,check=True,timeout=600)
    verify_web_api_binding(dst,45771)
    return dst
def http_ready(port,proc):
    with httpx.Client(trust_env=False,timeout=2) as h:
        for _ in range(80):
            if proc.poll() is not None:raise RuntimeError("isolated service failed to start")
            try:
                v=h.get(f"http://127.0.0.1:{port}/api/v1/health/local-review")
                if v.status_code==200 and v.json().get("revision")=="0034_research_management" and v.json().get("status")=="READY":return v.json()
            except httpx.HTTPError:pass
            time.sleep(.3)
    raise RuntimeError("isolated service failed readiness")
def probe(repo,sha,target,old):
    require(git(repo,"rev-parse","HEAD")==sha and not git(repo,"status","--porcelain","--untracked-files=no"),"source or tracked worktree changed")
    for port in PORTS:
        with socket.socket() as s:s.bind(("127.0.0.1",port))
    web=build(repo,sha,target)
    env={k:v for k,v in os.environ.items() if not k.startswith(("ASSIGN_","NEXT_PUBLIC_")) and k not in ("PGPASSWORD","DATABASE_URL","DEEPSEEK_API_KEY")}
    env.update(ASSIGN_INSTANCE_MODE="local-review",ASSIGN_WEB_MODE="platform",ASSIGN_SOURCE_PROFILE="standalone",ASSIGN_SCHEMA_RELEASE="workspace3",NEXT_PUBLIC_ASSIGN_ACCEPTANCE_PROFILE="local-review",ASSIGN_DISCOVERY_RECOVER_ON_START="0",ASSIGN_LOOPBACK_API_PORT="45771",ASSIGN_LOOPBACK_WEB_PORT="45770",ASSIGN_PLATFORM_ORIGIN="http://127.0.0.1:45770",NEXT_TELEMETRY_DISABLED="1",PYTHONDONTWRITEBYTECODE="1",ASSIGN_INSTANCE_DATA_ROOT=str(target/"runtime/artifacts"),ASSIGN_DATABASE_URL=f"postgresql://{APP}:{quote(private_credentials(target)[APP],safe='')}@127.0.0.1:{PORT}/{DB}",ASSIGN_RDKIT_PYTHON=str(D/"environments/chemistry/Scripts/python.exe"),ASSIGN_M2_VALIDATION_PROFILE="product",ASSIGN_RELEASE_SHA=sha)
    if not old:env.update(ASSIGN_AGENT_AUTH_MODE="local-byok",ASSIGN_ARCHIVED_PROVENANCE_ROOT=str(target/"frozen-provenance"))
    settings=read(target/"runtime/local-science.json")
    for k,v in settings.items():
        require(k in {"ASSIGN_PLIP_PYTHON","ASSIGN_PLIP_WSL_DISTRO","ASSIGN_PLIP_WSL_PYTHON","ASSIGN_ADMET_PYTHON","ASSIGN_ADMET_WSL_DISTRO","ASSIGN_ADMET_WSL_PYTHON","ASSIGN_REPORT_CJK_FONT"},"unexpected scientific setting")
        env[k]=v
    start=time.monotonic()
    with ExitStack() as cleanup:
        def launch(argv,cwd):
            proc=subprocess.Popen(argv,cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
            def stop():
                if proc.poll() is None:proc.terminate()
                proc.wait(timeout=20)
            cleanup.callback(stop);return proc
        api=launch([str(D/"environments/platform/Scripts/python.exe"),"-B","-m","uvicorn","skill_agent_phase1_2.backend.app:app","--host","127.0.0.1","--port","45771","--no-access-log","--no-proxy-headers"],repo)
        ah=http_ready(45771,api)
        app=launch(["node",str(web/"node_modules/next/dist/bin/next"),"start","-H","127.0.0.1","-p","45770"],web);wh=http_ready(45770,app)
        material=web/"verified-browser.json"
        subprocess.run(["node",str(Path(__file__).with_name("verify_same_data_reopen.cjs")),str(material),str(web/".next")],check=True,timeout=80)
        return {"sha":sha,"web_receipt_sha256":hash_file(material),"routes_sha256":hash_file(web/".next/routes-manifest.json"),"build_id":(web/".next/BUILD_ID").read_text().strip(),"web_health":wh,"api_health":ah,"web_receipt":str(material),"elapsed_ms":round((time.monotonic()-start)*1000)}
def execute(proof_file,sha):
    proof,_=verified_proof(proof_file);target=replica_target(proof);require(read(target/"RESTORED.json")["status"]=="PASS","missing restored copy")
    require((target/"frozen-provenance").is_dir(),"the immutable archive must first be installed on the replica")
    repo=Path(__file__).resolve().parents[1];sys.path.insert(0,str(repo))
    from skill_agent_phase1_2.backend.extension_migrations import verify_or_apply
    pin=target/"BIDIRECTIONAL_MARKERS.json"
    if pin.exists():ids=read(pin)
    else:ids=mark(target);put(pin,ids)
    before=lookup(target,ids);old=probe(D/"releases"/OLD,OLD,target,True);require(lookup(target,ids)==before,"old application changed extension data")
    with login(target) as c:
        c.row_factory=dict_row;r=verify_or_apply(c)
        require(not r.get("applied",False),"repeat migration unexpectedly applied")
    new=probe(repo,sha,target,False);require(lookup(target,ids)==before,"new application changed extension data")
    out=dict(gate="V1",status="PASS",environment="isolation",release_sha=sha,protected_data=read(target/"RESTORED.json"),utc=now(),old=old,new=new,markers=ids,unchanged_row_sha256=before,charges_micro_cny=0,provider_calls=0)
    f=target/"V1.json";put(f,out);print(f)
if __name__=="__main__":
    a=argparse.ArgumentParser();a.add_argument("--protection",required=True,type=Path);a.add_argument("--sha",required=True);s=a.parse_args();execute(s.protection,s.sha)
