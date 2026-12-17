"""Isolated PostgreSQL and synthetic contact evidence for unified assistant regression tests."""
import os
from pathlib import Path
import secrets
import socket
import subprocess

import pytest
import psycopg
from skill_agent_phase1_2.scientific import geometry_contacts as g, m2_contact_methods as m
from skill_agent_phase1_2.scientific.contracts import digest

@pytest.fixture(scope="module")
def cluster(tmp_path_factory):
    binary=os.environ.get("ASSIGN_M23_TEST_PG_BIN")
    if not binary:pytest.skip("Enable with the path to an already installed PostgreSQL bin directory")
    root=tmp_path_factory.mktemp("m23_owned_pg")
    port=39882
    with socket.socket() as sock:sock.bind(("127.0.0.1",port))
    password=secrets.token_hex(24)
    def invoke(name,*args,input=None):
        path=root/"pg-tools.log"
        with path.open("ab",buffering=0) as log:
            res=subprocess.run([str(Path(binary)/(name+".exe" if os.name=="nt" else name)),*map(str,args)],
                stdin=subprocess.DEVNULL,stdout=log,stderr=log,timeout=80,
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        if res.returncode:
            raise RuntimeError(name+": "+path.read_bytes()[-500:].decode("utf-8","replace").replace(password,"[redacted]"))
    # This throwaway synthetic role has no access to any ASSIGN deployment.
    pwfile=root/"bootstrap-password"
    try:
        with pwfile.open("x",encoding="ascii") as stream:stream.write(password)
        invoke("initdb","-D",root/"data","-U","m23_test","-A","scram-sha-256","--pwfile="+str(pwfile),"--no-locale","-E","UTF8")
    finally:pwfile.unlink(missing_ok=True)
    invoke("pg_ctl","-D",root/"data","-w","-l",root/"server.log","-o",f"-h 127.0.0.1 -p {port} -c shared_buffers=16MB","start")
    stem=f"postgresql://m23_test:{password}@127.0.0.1:{port}/"
    try:
        with psycopg.connect(stem+"postgres",autocommit=True) as c:
            for db in ("before_data","after_data"):
                c.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(db)))
        yield stem,port
    finally:invoke("pg_ctl","-D",root/"data","-m","fast","-w","stop")


def synthetic_analysis(label, states):
    rows = [{"canonical_position": i, "aa": "A", "observed": s != g.UNKNOWN,
             "states": {str(t): s for t in g.THRESHOLDS}} for i, s in enumerate(states, start=1)]
    return {"status": "COMPUTED", "id": "analysis-" + label, "research_id": "study",
            "pose_id": label, "pose_label": label, "molecule_id": "molecule-" + label,
            "role": "PARENT" if label == "native" else "REFERENCE",
            "source_type": "M2_STANDARD_BOLTZ" if label == "native" else "EXPERIMENTAL_COMPLEX",
            "accession": "synthetic-target", "species": "synthetic", "sequence_sha256": digest("seq"),
            "version_id": None, "source_review": digest(label), "method": m.DISTANCE,
            "protocol": g.PROTOCOL, "method_version": g.PROTOCOL, "mapping_basis": digest(rows),
            "scope_contract": m.SCOPE, "result_sha256": digest([label, rows]),
            "provenance": "ENGINEERING_FIXTURE", "rows": rows}
