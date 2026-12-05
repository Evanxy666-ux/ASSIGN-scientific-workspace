"""Operator regressions using only temporary data and an explicitly enabled loopback PG fixture."""
from pathlib import Path
import hashlib,json,os,sys
from unittest.mock import patch
from urllib.parse import urlparse
import psycopg,pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"scripts"))
import unified_ops_protection as protection
import stage_unified_release as stage
import secrets,socket,subprocess
@pytest.fixture
def cluster(tmp_path):
    if not os.environ.get("ASSIGN_M23_TEST_PG_BIN"):pytest.skip("Set ASSIGN_M23_TEST_PG_BIN for real loopback PG")
    pg=Path(os.environ["ASSIGN_M23_TEST_PG_BIN"]);data=tmp_path/"pgdata"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1",0));port=probe.getsockname()[1]
    assert port not in (20872,35872,39882,40872,43772,45872)
    password=secrets.token_hex(24)
    protection.command([pg/"initdb.exe","-D",data,"-U","m23_test","--no-locale","-E","UTF8","-A","trust"])
    (data/"pg_hba.conf").write_text("host all all 127.0.0.1/32 scram-sha-256\n",encoding="ascii")
    ctl=subprocess.run([str(pg/"postgres.exe"),"--single","-D",str(data),"-c","log_statement=none","template1"],input=("ALTER ROLE m23_test PASSWORD '"+password+"';\n").encode(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
    assert ctl.returncode==0
    protection.command([pg/"pg_ctl.exe","-D",data,"-w","-l",tmp_path/"pg.log","-o",f"-h 127.0.0.1 -p {port} -c shared_buffers=16MB","start"])
    stem=f"postgresql://m23_test:{password}@127.0.0.1:{port}/"
    try:
        with psycopg.connect(stem+"postgres",autocommit=True) as c:
            c.execute("CREATE DATABASE before_data");c.execute("CREATE DATABASE after_data")
        yield stem,port
    finally:
        protection.command([pg/"pg_ctl.exe","-D",data,"-m","fast","-w","stop"])


def test_receipt_prevents_mixed_build_and_drift(tmp_path,monkeypatch):
    monkeypatch.setattr(stage,"ACCEPT",tmp_path)
    r=tmp_path/"v1.json";sha="a"*40
    r.write_text(json.dumps(dict(gate="V1",status="PASS",environment="isolation",release_sha=sha)))
    ref=dict(path=str(r),sha256=protection.hash_file(r));idx=tmp_path/"index.json"
    idx.write_text(json.dumps(dict(env="isolation",release_sha=sha,gates={"V1":ref})))
    assert stage.check_receipts(idx,["V1"],sha,"isolation")["release_sha"]==sha
    with pytest.raises(RuntimeError,match="binding"):stage.check_receipts(idx,["V1"],"b"*40,"isolation")
    r.write_text(r.read_text()+" ")
    with pytest.raises(RuntimeError,match="file not bound"):stage.check_receipts(idx,["V1"],sha,"isolation")

@pytest.mark.skipif(os.name!="nt",reason="local Windows scientific platform operator")
def test_backup_file_tree_is_immutable(tmp_path):
    src=tmp_path/"src";src.mkdir();(src/"x").write_bytes(b"synthetic")
    result=protection.copy_source(src,tmp_path/"backup")
    assert result["x"]["sha256"]==hashlib.sha256(b"synthetic").hexdigest()
    with pytest.raises(RuntimeError,match="already populated"):protection.copy_source(src,tmp_path/"backup")
    assert (src/"x").read_bytes()==b"synthetic"

@pytest.mark.skipif(os.name!="nt",reason="native Windows pg_dump and pg_restore")
def test_exported_snapshot_restores_exact_rows(tmp_path,cluster,monkeypatch):
    stem,port=cluster;parsed=urlparse(stem)
    assert port not in protection.DATA and parsed.hostname=="127.0.0.1" and parsed.username=="m23_test"
    with psycopg.connect(stem+"before_data") as c:
        actual=Path(c.execute("show data_directory").fetchone()[0])
        c.execute("create table sample_anchor(id int primary key, scientific_label text)")
        c.execute("insert into sample_anchor values (1,'frozen')")
    monkeypatch.setattr(protection,"DATA",{port:actual});monkeypatch.setattr(protection,"USER","m23_test")
    result=protection.dump(tmp_path,port,"before_data",parsed.password,include_sql=True)
    assert result["rows"]==1 and {"database.dump","database.sql"}==set(result["dumps"])
    backup=tmp_path/"databases"/str(port)/"before_data"
    with psycopg.connect(stem+"before_data") as c:c.execute("UPDATE sample_anchor SET scientific_label='postcapture'")
    protection.command([protection.PG/"pg_restore.exe","-h","127.0.0.1","-p",port,"-U","m23_test","--no-password","--exit-on-error","-d","after_data",backup/"database.dump"],dict(os.environ,PGPASSWORD=parsed.password))
    with psycopg.connect(stem+"after_data") as c:
        assert c.execute("select scientific_label from sample_anchor").fetchone()[0]=="frozen"
        assert protection.lib.inventory(c)==(protection.read(backup/"tables.json"),protection.read(backup/"row-hashes.json"))


def test_receipt_is_atomic_and_never_overwritten(tmp_path):
    receipt=tmp_path/"ready.json"
    protection.put(receipt,{"state":"first"})
    with pytest.raises(FileExistsError):
        protection.put(receipt,{"state":"second"})
    assert protection.read(receipt)=={"state":"first"}
    assert not list(tmp_path.glob("*.pending"))

def test_router_build_must_target_only_expected_api(tmp_path):
    build=tmp_path/".next";build.mkdir();route=build/"routes-manifest.json"
    single={"source":"/api/v1/:path*","destination":"http://127.0.0.1:45771/api/v1/:path*"}
    routes={"beforeFiles":[],"afterFiles":[single],"fallback":[]}
    route.write_text(json.dumps({"rewrites":routes}))
    stage.verify_web_api_binding(tmp_path,45771)
    with pytest.raises(RuntimeError,match="incorrect browser API binding"):
        stage.verify_web_api_binding(tmp_path,20771)
    routes["beforeFiles"]=[{"source":"/clinical/:path*","destination":"http://127.0.0.1:20771/api/v1/:path*"}]
    route.write_text(json.dumps({"rewrites":routes}))
    with pytest.raises(RuntimeError,match="secondary rewrite"):
        stage.verify_web_api_binding(tmp_path,45771)
