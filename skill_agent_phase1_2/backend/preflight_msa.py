"""Prepare explicit MSA inputs on the original queue under a scoped transfer grant."""
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
from types import SimpleNamespace
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

from . import queue
from .artifacts import register, verified_bytes
from .config import PLATFORM_ROOT
from .db import event, json_value, new_id
from .prospective_inputs import scientific_json, source_run, store_bytes
from .prospective_review_import import verify_signatures
from ..run_paths import guarded
from ..scientific.contracts import canonical_json, digest, file_hash, sequence_hash
from ..scientific.msa_provider import alignment_csv
from ..scientific.msa_reference import produce_msa_binding


KIND = "EXPLICIT_MSA_PREPARATION"
DECODER = Path(__file__).resolve().parents[1] / "scientific" / "msa_boltz_decode.py"


def transfer_scope(rid, target, revision, mapping, query):
    return {"research_id": str(rid), "accession": target, "revision": revision,
            "mapping_sha256": mapping, "query_sha256": sequence_hash(query)}


def grant(scope):
    """Read an explicitly configured instance grant, never credentials from study uploads."""
    filename = os.environ.get("ASSIGN_MSA_TRANSFER_GRANT")
    if not filename:
        return None
    path = Path(filename)
    if not path.is_absolute() or path.resolve().is_relative_to(PLATFORM_ROOT.resolve()) or path.stat().st_size > 64_000:
        raise ValueError("INVALID_MSA_TRANSFER_GRANT")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != os.environ.get("ASSIGN_MSA_TRANSFER_GRANT_SHA256"):
        raise ValueError("MSA_TRANSFER_GRANT_CHANGED")
    proof = scientific_json(data)
    body = proof["authorization"]
    if body.get("scope") != scope:
        return None
    if (body.get("schema") != "ExplicitMsaTransfer.v1" or body.get("max_submissions") != 1
            or body.get("method") != "boltz-2.2.1/unpaired-env" or body.get("decoder_sha256") != file_hash(DECODER)
            or datetime.fromisoformat(body["expires_at"]) <= datetime.now(timezone.utc)):
        raise ValueError("INVALID_OR_EXPIRED_MSA_TRANSFER_GRANT")
    url = urlsplit(body["endpoint"])
    if (url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment
            or url.path not in ("", "/")):
        raise ValueError("UNTRUSTED_MSA_SERVICE")
    if body["runtime"] != "local" and not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", body["runtime"]):
        raise ValueError("INVALID_MSA_RUNTIME")
    if body["runtime"] == "local":
        if not Path(body["python"]).is_absolute() or not Path(body["python"]).is_file():
            raise ValueError("MSA_BOLTZ_PYTHON_MISSING")
    elif not re.fullmatch(r"/[a-zA-Z0-9_./-]+", body["python"]):
        raise ValueError("INVALID_MSA_RUNTIME_PYTHON")
    verify_signatures(canonical_json(body).encode(), body, SimpleNamespace(**proof["signatures"]),
                      roles=("preparer", "transfer_authorizer"), namespace="assign-explicit-msa-transfer-v1")
    return body


def schedule(conn, scope, mapping_pin):
    from .scientific_preflight import latest
    auth = grant(scope)
    if not auth:
        return "MSA_TRANSFER_AUTHORIZATION_REQUIRED"
    task = latest(conn, scope["research_id"])
    key = "msa.prepare." + digest([scope,digest(auth)])
    params = {"scope": scope, "mapping": mapping_pin, "grant_sha256": digest(auth)}
    conn.execute("""INSERT INTO tasks(id,run_id,node_key,kind,status,execution_id,parameters,required_capability)
        VALUES(%s,%s,%s,%s,'QUEUED',%s,%s,%s) ON CONFLICT(run_id,node_key) DO NOTHING""",
        (new_id(), task["run_id"], key, KIND, new_id(), json_value(params), KIND))
    state=conn.execute("SELECT status,error_code FROM tasks WHERE run_id=%s AND node_key=%s",
                       (task["run_id"],key)).fetchone()
    if state["status"] in ("NEEDS_REVIEW","FAILED","BLOCKED","CANCELLED","PAUSED"):
        return "MSA_RECONCILIATION_REQUIRED"
    return "MSA_PREPARATION_QUEUED"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("MSA_REDIRECT_DENIED")


def request(endpoint, suffix, data=None, *, archive=False):
    url = endpoint.rstrip("/") + suffix
    op = build_opener(ProxyHandler({}), NoRedirect())
    req = Request(url, data=data, headers={"User-Agent": "boltz"})
    limit = 16_000_000 if archive else 65536
    with op.open(req, timeout=10) as res:
        if res.status != 200 or res.geturl() != url:
            raise ValueError("MSA_SERVICE_RESPONSE_INVALID")
        raw = res.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("MSA_SERVICE_RESPONSE_SIZE")
    return raw if archive else scientific_json(raw)


def runtime_decode(auth, query, archive):
    script = DECODER.read_bytes()
    if hashlib.sha256(script).hexdigest() != auth["decoder_sha256"]:
        raise ValueError("MSA_DECODER_CHANGED")
    code = script.decode("utf8")
    if auth["runtime"] == "local":
        cmd = [auth["python"], "-I", "-B", "-c", code]
    else:
        cmd = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
               "-o","ForwardAgent=no","-o","ClearAllForwardings=yes",
               auth["runtime"], "CUDA_VISIBLE_DEVICES='' " + shlex.join([auth["python"], "-I", "-B", "-c", code])]
    payload = json.dumps({"query": query, "archive": base64.b64encode(archive).decode()}).encode()
    result = subprocess.run(cmd, input=payload, capture_output=True, timeout=90, check=True,
                            env={**os.environ, "CUDA_VISIBLE_DEVICES": ""})
    if len(result.stdout) > 24_100_000:
        raise ValueError("MSA_DECODER_OUTPUT_SIZE")
    files = {k: base64.b64decode(v, validate=True) for k,v in json.loads(result.stdout).items()}
    if set(files) != {"a3m","csv","npz"} or files["csv"] != alignment_csv(files["a3m"], query):
        raise ValueError("MSA_DECODER_OUTPUT_DRIFT")
    return files


def _current(conn, task):
    from .scientific_preflight import _lock_study, current_revision
    from ..execution_context import source_manifest_hash
    p = task["parameters"]
    scope = p["scope"]
    study = _lock_study(conn, scope["research_id"])
    queue.fenced(conn, task)
    run = conn.execute("SELECT research_id,source_manifest_sha256,desired_state FROM runs WHERE id=%s",(task["run_id"],)).fetchone()
    if (run["desired_state"]!="RUNNING" or str(run["research_id"]) != scope["research_id"] or run["source_manifest_sha256"] != source_manifest_hash()
            or study["target_accession"] != scope["accession"] or current_revision(conn, study["id"]) != scope["revision"]):
        raise RuntimeError("MSA_SCOPE_NO_LONGER_CURRENT")
    auth = grant(scope)
    if not auth or digest(auth) != p["grant_sha256"]:
        raise RuntimeError("MSA_TRANSFER_AUTHORIZATION_REQUIRED")
    return auth


def execute(db, task):
    from .preflight_materials import _store
    from .scientific_preflight import recheck_materials
    scope = task["parameters"]["scope"]
    rid = scope["research_id"]
    with db.transaction() as conn:
        auth = _current(conn, task)
        pin = task["parameters"]["mapping"]
        row = conn.execute("""SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id
            WHERE a.id=%s AND a.sha256=%s AND r.research_id=%s AND r.parameters->>'role'='mapping'""",
            (pin["artifact_id"], scope["mapping_sha256"], rid)).fetchone()
        mapping = json.loads(verified_bytes(row))
        query = "".join(r["aa"] for r in sorted(mapping["rows"],key=lambda r:r["construct_position"]))
        if sequence_hash(query) != scope["query_sha256"]:
            raise RuntimeError("MSA_QUERY_CHANGED")
        # Scope changes and grant renewal must never duplicate an unresolved outbound request.
        request_key = digest([rid, scope["accession"], scope["query_sha256"], auth["method"]])
        past = conn.execute("""SELECT e.kind,e.payload FROM events e JOIN runs r ON r.id=e.run_id
            WHERE r.research_id=%s AND e.payload->>'msa_request_key'=%s ORDER BY e.id""",(rid,request_key)).fetchall()
        accepted = [r["payload"]["ticket"] for r in past if r["kind"]=="MSA_SERVICE_TICKET"]
        if past and not accepted:
            raise RuntimeError("MSA_SUBMISSION_UNKNOWN_RECONCILE_ORIGINAL")
        if any(r["kind"]=="MSA_SERVICE_INTENT" and r["payload"].get("endpoint") != auth["endpoint"] for r in past):
            raise RuntimeError("MSA_ORIGINAL_TICKET_DESTINATION_REQUIRED")
        if len(set(accepted)) > 1:
            raise RuntimeError("MSA_TICKET_CONFLICT")
        ticket = accepted[0] if accepted else None
        if not past:
            event(conn,task["run_id"],"MSA_SERVICE_INTENT",{"msa_request_key":request_key,"scope":scope,
                  "endpoint":auth["endpoint"],"grant_sha256":digest(auth)})
    if not ticket:
        with db.transaction() as conn:
            auth = _current(conn,task)
            response = request(auth["endpoint"], "/ticket/msa", urlencode({"q":">101\n"+query+"\n","mode":"env"}).encode())
            ticket = response.get("id")
            if not isinstance(ticket,str) or not re.fullmatch("[a-zA-Z0-9_-]{1,160}",ticket):
                raise RuntimeError("MSA_SUBMISSION_UNKNOWN_RECONCILE_ORIGINAL")
            event(conn,task["run_id"],"MSA_SERVICE_TICKET",{"msa_request_key":request_key,"ticket":ticket})
    with db.transaction() as conn:
        auth = _current(conn,task)
    checks = (task.get("result") or {}).get("status_checks", 0) + 1
    try:
        status = request(auth["endpoint"], "/ticket/"+ticket)["status"]
    except (OSError, TimeoutError):
        status = "UNKNOWN"
    if status in ("PENDING","RUNNING","UNKNOWN"):
        if checks >= 60:
            raise RuntimeError("MSA_TICKET_AWAITING_RECONCILIATION")
        with db.transaction() as conn:
            queue.wait_external(conn, task, delay_seconds=20, result={"status":status,"status_checks":checks})
        return
    if status != "COMPLETE":
        raise RuntimeError("MSA_SERVICE_RETURNED_FAILURE")
    archive = request(auth["endpoint"],"/result/download/"+ticket,archive=True)
    with db.transaction() as conn:
        auth = _current(conn,task)
    from threading import Event, Thread
    stop = Event()
    def renew():
        while not stop.wait(max(1,db.settings.heartbeat_seconds)):
            if not queue.heartbeat(db,task):
                break
    thread=Thread(target=renew,daemon=True)
    thread.start()
    try:
        files = runtime_decode(auth,query,archive)
    finally:
        stop.set()
        thread.join()
    with tempfile.TemporaryDirectory() as folder:
        paths = {}
        for fmt,raw in files.items():
            paths[fmt] = Path(folder)/("explicit."+fmt)
            paths[fmt].write_bytes(raw)
        binding = produce_msa_binding(paths["csv"],paths["npz"],query_sequence=query,
                                      expected_raw_sha256=file_hash(paths["csv"]),expected_reference_sha256=file_hash(paths["npz"]))
    with db.transaction() as conn:
        _current(conn,task)
        provenance = "Boltz explicit MSA service receipt " + request_key
        pins = {role:_store(conn,rid,role,files[fmt],provenance) for role,fmt in (("msa_raw","csv"),("msa_processed","npz"))}
        receipt={"scope":scope,"ticket":ticket,"method":auth["method"],"service":auth["endpoint"],"grant_sha256":digest(auth),
                 "runtime":auth["runtime"],"decoder_sha256":auth["decoder_sha256"],"pins":pins,"binding":binding}
        run,ex,_ = source_run(conn,rid,"msa_service",digest(receipt),provenance,"UNREVIEWED_INPUT")
        dest = guarded(PLATFORM_ROOT/"prospective_inputs"/str(rid)/str(run))
        dest.mkdir(parents=True,exist_ok=True)
        for name,raw,kind in (("source.a3m",files["a3m"],"MSA_SERVICE_ALIGNMENT"),("service.tar.gz",archive,"MSA_SERVICE_ARCHIVE"),
                              ("receipt.json",canonical_json(receipt).encode(),"MSA_SERVICE_RECEIPT")):
            store_bytes(dest/name,raw)
            register(conn,run,ex,dest/name,kind)
        queue.finish(conn,task,"COMPLETED",result={"status":"EXPLICIT_MSA_REGISTERED","pins":pins})
        recheck_materials(conn,rid,scope["revision"],digest(receipt))
