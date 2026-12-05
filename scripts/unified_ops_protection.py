"""Capture a read-only, application-consistent scientific backup without credentials in logs."""
from pathlib import Path
import datetime, hashlib, importlib.util, json, os, shutil, subprocess, sys, uuid
import psycopg

D=Path("D:/ASSIGN")
QA=D/"qa"; ARC=QA/"m23-cutover-archive-20261205"; ACCEPT=QA/"m23-formal-20770-acceptance-20261205"
FORM=QA/"m22/formal-analysis-closeout"; A=QA/"m23a-reviewed/candidate-39770"; B=QA/"m23-ab-delivery/science-43772"; REC=QA/"m23-project-progress/project_recovery_data"
OLD="61eeb86908069a29a30bdea959c99208f3e17f8a"; PG=D/"environments/postgresql/bin"; USER="assign_unified_owner"
DATA={20872:D/"runtime/postgres/data",40872:A/"pgdata",43772:B/"pgdata"}
NAMES={20872:("assign_unified",),40872:("assign_reviewed_before","assign_reviewed_after","assign_m23_agent_audit"),43772:("assign_project_agent_control","assign_m23b_control","assign_b1_after","assign_b2_before","assign_b3_before","assign_project_recovery")}
def load(name,p):
    spec=importlib.util.spec_from_file_location(name,p);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()
def require(cond,reason):
    if not cond:raise RuntimeError(reason)
def put(p,data):
    # Publish complete immutable evidence only. NTFS hard-link creation fails if
    # another verifier already produced this receipt.
    draft=p.with_name(p.name+"."+uuid.uuid4().hex+".pending")
    try:
        with draft.open("x",encoding="utf8") as f:
            json.dump(data,f,indent=2,ensure_ascii=False,default=str)
            f.flush();os.fsync(f.fileno())
        os.link(draft,p)
    finally:
        draft.unlink(missing_ok=True)
def hash_file(p):
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest() if hasattr(hashlib,"file_digest") else chunk_hash(f)
def chunk_hash(f):
    h=hashlib.sha256()
    for b in iter(lambda:f.read(2**20),b""):h.update(b)
    return h.hexdigest()
def command(args,env=None):
    p=subprocess.run([str(x) for x in args],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=env,timeout=480,creationflags=subprocess.CREATE_NO_WINDOW)
    require(p.returncode==0,Path(args[0]).name+" failed code "+str(p.returncode))
def read(p):return json.loads(p.read_bytes().decode("utf-8-sig"))
def connect(port,db,password):
    return psycopg.connect(host="127.0.0.1",port=port,user=USER,dbname=db,password=password,connect_timeout=5,options="-c timezone=UTC -c default_transaction_read_only=on -c statement_timeout=90000")
def source_creds(port):
    if port==20872:return None
    require(port in (40872,43772),"unknown source PG")
    return credential_module(A if port==40872 else B).passwords()[USER]
def dump(folder,port,dbname,pw,*,include_sql=False):
    dst=folder/"databases"/str(port)/dbname;dst.mkdir(parents=True)
    with connect(port,dbname,pw) as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db,p,d=c.execute("select current_database(),inet_server_port(),current_setting('data_directory')").fetchone()
        require((db,p)==(dbname,port) and Path(d).resolve()==DATA[port].resolve(),"database scope mismatch")
        snap=c.execute("select pg_export_snapshot()").fetchone()[0]
        tables,rows=lib.inventory(c)
        put(dst/"tables.json",tables);put(dst/"row-hashes.json",rows)
        env=dict(os.environ);env.pop("PGOPTIONS",None)
        if pw:env["PGPASSWORD"]=pw
        outputs={}
        for kind,ext in ([("custom","dump"),("plain","sql")] if include_sql else [("custom","dump")]):
            target=dst/("database."+ext)
            command([PG/"pg_dump.exe","-h","127.0.0.1","-p",port,"-U",USER,"--no-password","--format",kind,"--snapshot",snap,"--file",target,dbname],env)
            if kind=="custom":command([PG/"pg_restore.exe","--list",target])
            outputs[target.name]={"sha256":hash_file(target),"bytes":target.stat().st_size}
        return dict(port=port,db=dbname,tables=len(tables),rows=sum(t["rows"] for t in tables.values()),table_digest=hash_file(dst/"tables.json"),row_digest=hash_file(dst/"row-hashes.json"),dumps=outputs)
def file_list(root):
    if root.is_file():return [root]
    require(root.is_dir(),"missing folder "+str(root))
    return lib.files(root)
def copy_source(src,dst):
    items=file_list(src);out={}
    for p in items:
        k=p.relative_to(src).as_posix() if src.is_dir() else p.name
        q=dst/k if src.is_dir() else dst
        q.parent.mkdir(parents=True,exist_ok=True)
        require(not q.exists(),"backup destination already populated")
        shutil.copy2(p,q);v=hash_file(p)
        require(hash_file(q)==v,"copied file checksum mismatch")
        if src==D/"runtime/artifacts" and k.startswith("cpu-artifacts/") and len(p.name)==64:require(v==p.name,"content-address mismatch")
        out[k]=dict(bytes=q.stat().st_size,sha256=v)
    require(file_list(src)==items,"source list changed")
    return out
def run():
    require(all(Path(read(D/"runtime/service"/(k+".json"))["repo"]).resolve()==(D/"releases"/OLD).resolve() for k in ("Web","Api")),"production owner/version changed")
    os.environ.update(ASSIGN_INSTANCE_DATA_ROOT=str(D/"runtime/artifacts"),ASSIGN_INSTANCE_MODE="local-review",ASSIGN_DISCOVERY_RECOVER_ON_START="0")
    sys.path.insert(0,str(D/"releases"/OLD))
    from skill_agent_phase1_2.backend import app_drain
    require(Path(app_drain.__file__).resolve().is_relative_to((D/"releases"/OLD).resolve()),"wrong active code")
    obs=load("formal_observer",QA/"m22/formal-registration-42447e39/registration-observer.py")
    first=obs.snapshot();require(first["status"]=="PASS","formal quiescence: "+str(first["blocking"]))
    ts=datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out=ARC/ts;out.mkdir();put(out/"pre-quiescence.json",first)
    srcs={"formal-artifacts":D/"runtime/artifacts","before-db-raw":FORM/"protection-20261201T142358368586Z"/"database.dump","before-capture-artifacts":FORM/"protection-20261201T142358368586Z/artifacts","before-capture-config":FORM/"protection-20261201T142358368586Z/configuration","after-db-raw":FORM/"z3/database.dump","after-capture-metadata":FORM/"z3/capture.json","a-before":A/"before-artifacts","a-after":A/"after-artifacts","a-index":A/"archive-registry-blue.json","a-legacy":A/"legacy-originals","b1":B/"B1-artifacts","b2":B/"B2-artifacts","b3":B/"B3-artifacts","b-index":B/"science-registry.json","recovery-scope":REC/"PROJECT_SCOPE.json","recovery":REC/"artifacts","finance":QA/"m23-project-progress/CANDIDATE_DELIVERY_FINANCE_20261203T062644187326Z.json","handoff":QA/"m23-project-progress/FINAL_CONSOLIDATED_A_B_PROJECT_HANDOFF_5029710.json"}
    for p in (FORM/"protection-20261201T142358368586Z").glob("*.json"):srcs["before-"+p.name]=p
    config=[D/"Open-ASSIGN.cmd",D/"runtime/local-science.json",D/"runtime/case-library.json",*(D/"runtime/m2-releases").glob("*.json"),*(D/"runtime/service").glob("*.json")]
    size=sum(p.stat().st_size for src in srcs.values() for p in file_list(src))
    require(shutil.disk_usage(ARC).free>size*2+10*2**30,"disk floor")
    db=[]
    # Validate snapshot identity and financial evidence on the exact original file.
    require(hash_file(srcs["before-db-raw"])=="0393bf48e8657e021af8d94ee25cb71a6eeeb024c2d1183d83c322ef86626c76","before raw snapshot drift")
    require(hash_file(srcs["after-db-raw"])=="d7a0ae0f8fe334761190981c4fe4a10f133e7fac4a28bf74c2cdfec41e5ccb69","after raw snapshot drift")
    for port,names in NAMES.items():
        pw=source_creds(port)
        for name in names:db.append(dump(out,port,name,pw,include_sql=(port==20872)))
    put(out/"database-index.json",db)
    cfg={}
    for p in config:cfg[p.relative_to(D).as_posix()]=copy_source(p,out/"config"/p.relative_to(D))
    put(out/"config-index.json",cfg)
    index={}
    for key,src in srcs.items():
        files=copy_source(src,out/key);put(out/(key+"-manifest.json"),files)
        index[key]=dict(source=str(src),files=len(files),bytes=sum(v["bytes"] for v in files.values()),manifest_sha256=hash_file(out/(key+"-manifest.json")))
    put(out/"file-index.json",index)
    for row in db:
        with connect(row["port"],row["db"],source_creds(row["port"])) as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            tables,rows=lib.inventory(c)
            require(tables==read(out/"databases"/str(row["port"])/row["db"]/"tables.json"),"source changed "+row["db"])
    for key,src in srcs.items():
        recorded=read(out/(key+"-manifest.json"))
        paths=file_list(src)
        for path in paths:
            name=path.relative_to(src).as_posix() if src.is_dir() else path.name
            require(name in recorded and hash_file(path)==recorded[name]["sha256"],"source bytes changed: "+key)
        require(len(paths)==len(recorded),"source membership changed: "+key)
    for path in config:
        rel=path.relative_to(D).as_posix()
        require(hash_file(path)==cfg[rel][path.name]["sha256"],"configuration changed during capture")
    final=obs.snapshot();put(out/"post-quiescence.json",final)
    require(final["status"]=="PASS" and first["second_digest"]==final["second_digest"],"formal watermark changed")
    result=dict(status="PASS",started=first["observed_utc"],ended=now(),path=str(out),release=OLD,db=db,files=index,quiescence=final["second_digest"])
    put(out/"STAGE0.json",result);put(ACCEPT/("STAGE0_"+ts+".json"),result)
    print("PASS STAGE0",out,len(db),"DBs",sum(x["files"] for x in index.values()),"files",flush=True)
# Avoid importing host-specific scientific operators for CLI help or synthetic tests.
class _Inventory:
    def __getattr__(self, key):
        module=self.__dict__.get("_module")
        if module is None:
            module=load("formal_inventory",QA/"m181/protect-formal.py")
            self._module=module
        return getattr(module,key)
lib=_Inventory()
def credential_module(directory):
    operator=load("isolated_pg_operator",QA/"m23a-reviewed/reviewed_cluster.py")
    operator.I=directory
    return operator
if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture",action="store_true",required=True,help="create a new on-disk protection point")
    parser.parse_args()
    ARC.mkdir(parents=True,exist_ok=True);ACCEPT.mkdir(parents=True,exist_ok=True)
    run()
