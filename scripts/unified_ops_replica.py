"""Restore and verify the captured data into one specifically owned loopback cluster."""
import argparse, datetime, json, os, re, secrets, shutil, socket, subprocess, sys
from pathlib import Path
import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from unified_ops_protection import ACCEPT, ARC, D, OLD, PG, QA, USER, command, copy_source, hash_file, lib, now, put, credential_module, read, require
DB="assign_unified";APP="assign_unified_app"; PORT=45872
def verified_proof(path):
    file=Path(path).resolve(strict=True)
    require(file.name=="STAGE0.json" and file.parent.parent==ARC.resolve(),"invalid protection point path")
    doc=read(file)
    require(doc["status"]=="PASS" and Path(doc["path"]).resolve()==file.parent and doc["release"]==OLD,"unverified capture")
    return file.parent,doc
def private_credentials(target,create=False):
    rc=credential_module(target)
    p=target/"operator-database-credentials.dpapi"
    if create:
        require(not p.exists(),"replica operator file already exists")
        with p.open("xb") as f:f.write(rc.transform(json.dumps({USER:secrets.token_urlsafe(36),APP:secrets.token_urlsafe(36)}).encode(),True))
    return json.loads(rc.transform(p.read_bytes(),False))
def login(target,name=DB,role=USER):
    p=private_credentials(target)[role]
    c=psycopg.connect(host="127.0.0.1",port=PORT,user=role,dbname=name,password=p,connect_timeout=5,options="-c timezone=UTC -c statement_timeout=90000")
    if role==USER:
        actual=c.execute("select inet_server_port(),current_setting('data_directory'),current_database()").fetchone()
        require(actual[0]==PORT and Path(actual[1]).resolve()==(target/"pgdata").resolve() and actual[2]==name,"replica target identity changed");c.commit()
    return c
def replica_target(proof):
    info=read(ACCEPT/("REP_READY_"+proof.name+".json"))
    target=Path(info["target"]).resolve()
    require(target.parent==ACCEPT.resolve() and target.name.startswith("replica-"+proof.name),"replica pointer escaped")
    marker=target/"RESTORED.json"
    require(hash_file(marker)==info["receipt_sha256"] and read(marker)["status"]=="PASS","replica readiness changed")
    return target

def restore(proof,doc):
    target=ACCEPT/("replica-"+proof.name)
    pointer=ACCEPT/("REP_READY_"+proof.name+".json")
    if pointer.exists():
        already=replica_target(proof)
        print(json.dumps({"status":"PASS","target":str(already),"reused":True}));return
    if target.exists():
        # A failed attempt remains immutable. A new attempt has another directory
        # and can only start after the original cluster has demonstrably released the port.
        require((target/"RESTORE_FAILED.json").is_file(),"existing replica is incomplete; reconcile first")
        target=ACCEPT/("replica-"+proof.name+"-"+datetime.datetime.now(datetime.timezone.utc).strftime("%H%M%S%f"))
    available=lib.Memory();import ctypes
    available.length=ctypes.sizeof(available);require(ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(available)) and available.free>=3072*2**20,"RESTORE_REQUIRES_3072_MIB")
    with socket.socket() as s:s.bind(("127.0.0.1",PORT))
    source=proof/"databases/20872/assign_unified"
    formal=next(row for row in doc["db"] if row["port"]==20872 and row["db"]==DB)
    require(hash_file(source/"database.dump")==formal["dumps"]["database.dump"]["sha256"],"backup dump changed")
    require(hash_file(source/"tables.json")==formal["table_digest"] and hash_file(source/"row-hashes.json")==formal["row_digest"],"DB inventory changed")
    target.mkdir()
    started=False
    try:
        cred=private_credentials(target,True);pgdata=target/"pgdata"
        # Bootstrap via single-user SQL on stdin while the cluster has no listener.
        # Install scram-only authentication before any TCP server can start.
        command([PG/"initdb.exe","-D",pgdata,"-U",USER,"--encoding=UTF8","--locale=C","--auth=trust","--no-instructions"])
        (pgdata/"pg_hba.conf").write_text("host all all 127.0.0.1/32 scram-sha-256\n",encoding="ascii")
        query=("ALTER ROLE "+USER+" PASSWORD '"+cred[USER]+"';\n").encode("ascii")
        process=subprocess.run([str(PG/"postgres.exe"),"--single","-D",str(pgdata),"-c","log_statement=none","-c","log_min_error_statement=panic","template1"],input=query,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=25,creationflags=subprocess.CREATE_NO_WINDOW)
        require(process.returncode==0,"isolated role bootstrap failed")
        command([PG/"pg_ctl.exe","start","-D",pgdata,"-l",target/"postgres.log","-o",f"-p {PORT} -c listen_addresses=127.0.0.1 -c shared_buffers=32MB -c max_connections=32","-w","-t","40"])
        started=True
        draft_db=DB+"_restore_draft"
        with login(target,"postgres") as c:
            c.autocommit=True
            c.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(APP),sql.Literal(cred[APP])))
            c.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(draft_db),sql.Identifier(USER)))
        command([PG/"pg_restore.exe","-h","127.0.0.1","-p",PORT,"-U",USER,"-w","--exit-on-error","--single-transaction","-d",draft_db,source/"database.dump"],dict(os.environ,PGPASSWORD=cred[USER]))
        with login(target,draft_db) as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            tables,rows=lib.inventory(c)
            require(tables==read(source/"tables.json") and rows==read(source/"row-hashes.json"),"Restored database rows differ")
        artifact_dir=target/"runtime/artifacts.pending"
        inventory=copy_source(proof/"formal-artifacts",artifact_dir)
        require(inventory==read(proof/"formal-artifacts-manifest.json") and hash_file(proof/"formal-artifacts-manifest.json")==doc["files"]["formal-artifacts"]["manifest_sha256"],"Restored files differ")
        app_cfg=proof/"config/runtime"
        for name in ("local-science.json","case-library.json"):shutil.copy2(app_cfg/name,target/"runtime"/name)
        parser=Path(os.environ["USERPROFILE"])/".cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe"
        out=subprocess.check_output([str(parser),"-B",str(Path(__file__).with_name("verify_recovered_scientific_files.py")),str(artifact_dir),str(proof/"formal-artifacts-manifest.json"),str(QA/"m22/formal-analysis-closeout/p3/FORMAL_SCIENTIFIC_COMPLETE.json")],timeout=90,creationflags=subprocess.CREATE_NO_WINDOW)
        result=dict(status="PASS",phase="database-and-artifact-restore",utc=now(),proof=str(proof),target=str(target),role=APP,port=PORT,available_mib=available.free//2**20,restored_tables=len(tables),restored_rows=sum(t["rows"] for t in tables.values()),restored_files=len(inventory),parsers=json.loads(out),extension_migration="pending",old_new_compatibility="pending",frozen_provenance="pending")
        # Only verified DB rows and verified bytes become visible under the normal names.
        os.rename(artifact_dir,target/"runtime/artifacts")
        with login(target,"postgres") as c:
            c.autocommit=True
            c.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(sql.Identifier(draft_db),sql.Identifier(DB)))
        put(target/"RESTORED.json",result)
        put(pointer,{"target":str(target),"receipt_sha256":hash_file(target/"RESTORED.json")})
        print(json.dumps({k:result[k] for k in ("status","phase","target","port","restored_tables","restored_rows","restored_files")}))
    except BaseException as exc:
        state={"status":"FAILED","error_class":type(exc).__name__,"started":started,"utc":now()}
        if started:
            try:
                with login(target,"postgres") as c:pass
                command([PG/"pg_ctl.exe","stop","-D",target/"pgdata","-m","fast","-w","-t","30"])
                state["owned_cluster_stopped"]=True
            except Exception as err:state["cleanup_error"]=type(err).__name__
        put(target/"RESTORE_FAILED.json",state)
        raise

def ext(proof, mode):
    target=replica_target(proof);rr=read(target/"RESTORED.json")
    require(rr["status"]=="PASS" and rr["port"]==PORT,"replica not verified")
    with login(target) as c:
        c.row_factory=dict_row
        check=mode=="check-extension"
        if check:c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        from skill_agent_phase1_2.backend.extension_migrations import verify_or_apply
        verify_or_apply(c,verify_only=check)
        require(c.execute("select version_num from alembic_version").fetchone()["version_num"]=="0034_research_management","base migration revision changed")
        rows=c.execute("select version,script_sha256,schema_fingerprint from assign_extension_migrations order by version").fetchall()
        require(len(rows)>0,"no applied extension")
        print(json.dumps(rows,default=str))
if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument("action",choices=["restore","apply-extension","check-extension"]);parser.add_argument("--proof",required=True)
    args=parser.parse_args();proof,doc=verified_proof(args.proof)
    if args.action=="restore":restore(proof,doc)
    else:ext(proof,args.action)
