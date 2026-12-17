"""Reconcile an owned candidate cluster with its frozen protection point before retirement."""
from pathlib import Path
import argparse,json
from unified_ops_protection import DATA,ACCEPT,NAMES,connect,source_creds,require,lib,read,hash_file
from unified_ops_replica import verified_proof


def verify(port,release,preflight=False):
    require(port in (40872,43772),"unsupported candidate")
    stage=ACCEPT/("release-"+release)/"RELEASE_STAGED.json"
    saved=read(stage)
    require(saved["status"]=="PASS" and saved["new"]==release,"unattested target release")
    proof,doc=verified_proof(saved["protection"])
    require(hash_file(proof/"STAGE0.json")==saved["protection_sha256"],"protection point has changed")
    sources={row["db"]:row for row in doc["db"] if row["port"]==port}
    require(set(sources)==set(NAMES[port]),"unattested or missing databases")
    password=source_creds(port)
    for name,metadata in sources.items():
        expected=proof/"databases"/str(port)/name/"tables.json"
        require(hash_file(expected)==metadata["table_digest"],"database inventory changed")
        with connect(port,name,password) as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            db,pid,path=c.execute("select current_database(),inet_server_port(),current_setting('data_directory')").fetchone()
            require(db==name and pid==port and Path(path).resolve()==DATA[port].resolve(),"candidate database identity mismatch")
            tables,_=lib.inventory(c)
            require(tables==read(expected),"candidate acquired data since the frozen protection point: "+name)
    with connect(port,"postgres",password) as c:
        candidates={row[0] for row in c.execute("select datname from pg_database where not datistemplate and datname <> 'postgres'")}
        require(candidates==set(sources),"unarchived databases exist")
        clients=c.execute("select count(*) from pg_stat_activity where backend_type='client backend' and pid<>pg_backend_pid()").fetchone()[0]
        if not preflight:require(clients==0,"other clients remain on candidate PG")
    print(json.dumps({"status":"PASS","port":port,"databases":len(sources),"other_clients":clients,"preflight":preflight}))


if __name__=="__main__":
    cli=argparse.ArgumentParser();cli.add_argument("port",type=int,choices=(40872,43772))
    cli.add_argument("--release",required=True);cli.add_argument("--preflight",action="store_true");args=cli.parse_args()
    import re
    require(re.fullmatch("[0-9a-f]{40}",args.release),"invalid release SHA")
    verify(args.port,args.release,args.preflight)
