"""Additive, independently versioned extension. Never update alembic_version."""
import hashlib
import json
from pathlib import Path

from ..scientific.contracts import digest
from ..providers.deepseek_byok import RETURNED_MODELS
from . import cny_ledger as ledger

VERSION = "ext_0001_unified_assistant_and_cny_ledger"
FILES = Path(__file__).with_name("migrations_ext")
TABLES = ("assign_extension_migrations","assistant_run","cny_provider_ledger","cny_provider_call","cny_unknown_fence")
RECEIPT_SHA = "4565c7ea23e48734e95e18a76fd0d1c553c50d75636c08f8a5381232597bc5fb"


def fingerprint(conn, tables=TABLES):
    """Hash actual names, types, order, defaults, checks, FK targets and indexes."""
    params=(list(tables),)
    queries=[
        """SELECT c.relname,a.attname,a.attnum,format_type(a.atttypid,a.atttypmod) AS type,
            a.attnotnull,a.attidentity,pg_get_expr(d.adbin,d.adrelid) AS default_expr
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_attribute a ON a.attrelid=c.oid LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
            WHERE n.nspname='public' AND c.relname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped
            ORDER BY c.relname,a.attnum""",
        """SELECT c.relname,k.conname,pg_get_constraintdef(k.oid) AS definition FROM pg_constraint k
            JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relname=ANY(%s) ORDER BY c.relname,k.conname""",
        """SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public'
            AND tablename=ANY(%s) ORDER BY tablename,indexname""",
    ]
    return digest([conn.execute(query,params).fetchall() for query in queries])


def historic_seed(conn):
    proof=(FILES/"ext_0001_cny_evidence.json").read_bytes()
    # git/Windows checkouts may use CRLF; the canonical evidence digest is LF.
    if hashlib.sha256(proof.replace(b"\r\n",b"\n")).hexdigest() != "1dac47d54c81b34bd18f6633c25a87648e895ea2d4f23ab64958af0bc6306285":
        raise RuntimeError("CNY_HISTORY_SOURCE_BYTES_MISMATCH")
    seed=json.loads(proof)
    holds=seed["sealed"]
    historical=seed["historical_agent_upper"]+seed["accounted_agent_micro"]+sum(h["reserved_micro"] for h in holds)
    if (seed["source_sha256"],seed["accounted_count"],len(holds),historical)!=(RECEIPT_SHA,77,3,1841022):
        raise RuntimeError("CNY_HISTORY_EVIDENCE_MISMATCH")
    conn.execute("""INSERT INTO cny_provider_ledger
        (ledger_id,currency,ceiling_micro_cny,seeded_historical_micro_cny,seeded_unsettled_holds_micro_cny,seed_evidence_sha256)
        VALUES (%s,'CNY',%s,%s,%s,%s)""",(ledger.LEDGER,ledger.CEILING,historical,sum(h["reserved_micro"] for h in holds),RECEIPT_SHA))
    for h in holds:
        conn.execute("""INSERT INTO cny_unknown_fence(invocation_id,purpose,run_or_generation_id,step_key,prompt_sha256,
            operation_fingerprint,reserved_micro_cny,reason) VALUES(%s,'RESEARCH_ASSISTANT',%s,%s,%s,%s,%s,%s)""",
            (h["invocation_id"],h["run_id"],h["step_key"],h["prompt_sha"],h["reconciliation_sha"],h["reserved_micro"],h["reason"]))


def reconcile_legacy_syncraft(conn, *, verify_only=False):
    """Group immutable generations/dispatches/replies/finals by their real operation.
    Never count two events for a single external call. Re-scan after rolling forward
    in case an old application recorded legitimate work in the meantime.
    """
    records=conn.execute("""SELECT id,research_id,kind,content_sha256,metadata->>'status' AS status,
        metadata->>'model' AS model,metadata->>'response_model' AS response_model,
        metadata->>'proposal_provenance' AS provenance,metadata->'usage' AS usage,
        metadata->>'input_sha256' AS input_hash,metadata->>'output_sha256' AS output_hash,
        created_at FROM input_batches WHERE kind=ANY(%s) ORDER BY created_at,id""",
        (["CPU_AI_GENERATION","CPU_AI_DISPATCH","CPU_AI_RESPONSE","CPU_AI_FINAL"],)).fetchall()
    intents={(r["research_id"],digest(str(r["id"]))):r for r in records if r["kind"]=="CPU_AI_GENERATION"}
    groups={}
    for r in records:
        if r["kind"]=="CPU_AI_GENERATION":
            continue
        key=(r["research_id"],r["content_sha256"])
        if r["kind"] in groups.setdefault(key,{}):
            raise RuntimeError("CNY_HISTORY_DUPLICATE_EVENT")
        groups[key][r["kind"]]=r
    for key,events in groups.items():
        claim=events.get("CPU_AI_DISPATCH")
        if not claim:
            if any(x["provenance"]=="REAL_COMPUTED" for x in events.values()):
                raise RuntimeError("CNY_HISTORY_DISPATCH_MISSING")
            continue
        intent=intents.get(key)
        if not intent:
            raise RuntimeError("CNY_HISTORY_GENERATION_MISSING")
        exists=conn.execute("""SELECT 1 FROM cny_provider_call WHERE purpose='SYNCRAFT_AI_EDIT'
            AND run_or_generation_id=%s AND step_key='generate'""",(intent["id"],)).fetchone()
        if exists:
            continue
        final=events.get("CPU_AI_FINAL")
        reply=events.get("CPU_AI_RESPONSE")
        r=reply or final or {}
        if r.get("provenance")=="SIMULATED":
            continue
        counts=ledger.usage_counts(r.get("usage"))
        if (not counts or r.get("provenance")!="REAL_COMPUTED" or
                r.get("response_model") not in RETURNED_MODELS.get(intent["model"],())):
            # Pre-ledger requests carried no proven UTF-8 reservation. Retain
            # the source records and stop rollout until a bound can be verified.
            raise RuntimeError("CNY_LEGACY_CALL_BOUND_UNVERIFIED: "+str(intent["id"]))
        if reply and final and final["provenance"]=="REAL_COMPUTED" and (
                final["usage"]!=reply["usage"] or final["output_hash"]!=reply["output_hash"]):
            raise RuntimeError("CNY_LEGACY_RESPONSE_CONFLICT")
        if verify_only:
            raise RuntimeError("CNY_LEGACY_CALL_NEEDS_MIGRATION: "+str(intent["id"]))
        i,o=counts
        charge=i*ledger.INPUT_PRICE+o*ledger.OUTPUT_PRICE
        conn.execute("""INSERT INTO cny_provider_call(id,ledger_id,purpose,study_id,run_or_generation_id,step_key,
            model_id,prompt_sha256,input_bound_bytes,max_output_tokens,reserved_micro_cny,charged_micro_cny,
            input_tokens,output_tokens,state,response_sha256,operation_fingerprint,created_at,settled_at)
            VALUES(%s,%s,'SYNCRAFT_AI_EDIT',%s,%s,'generate',%s,%s,NULL,4096,0,%s,%s,%s,'ACCOUNTED_UPPER',%s,%s,%s,%s)""",
            (claim["id"],ledger.LEDGER,intent["research_id"],intent["id"],intent["model"],claim["input_hash"],charge,i,o,
             r["output_hash"],digest(["legacy-syncraft",str(intent["id"])]),claim["created_at"],r["created_at"]))


def verify_or_apply(conn, *, verify_only=False):
    """Called inside a transaction. First application uses the migration owner;
    subsequent checks support the runtime role without DDL privileges.
    """
    ledger.lock(conn)
    conn.execute("SET LOCAL search_path TO public, pg_catalog")
    rev=conn.execute("SELECT version_num FROM alembic_version").fetchall()
    if [r["version_num"] for r in rev]!=["0034_research_management"]:
        raise RuntimeError("EXT_BASE_REVISION_MISMATCH")
    raw=(FILES/(VERSION+".sql")).read_bytes()
    sha=hashlib.sha256(raw).hexdigest()
    present=conn.execute("""SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname=ANY(%s) ORDER BY relname""",(list(TABLES),)).fetchall()
    if not present:
        if verify_only:
            raise RuntimeError("EXT_MIGRATION_REQUIRED")
        conn.execute(raw.decode("utf-8"),prepare=False)
        signature=fingerprint(conn)
        conn.execute("INSERT INTO assign_extension_migrations(version,script_sha256,schema_fingerprint) VALUES(%s,%s,%s)",
                     (VERSION,sha,signature))
        historic_seed(conn)
        applied=True
    else:
        if len(present)!=len(TABLES):
            raise RuntimeError("EXT_SCHEMA_INCOMPLETE")
        entry=conn.execute("SELECT * FROM assign_extension_migrations WHERE version=%s",(VERSION,)).fetchone()
        if not entry or entry["script_sha256"]!=sha:
            raise RuntimeError("EXT_SCRIPT_HASH_MISMATCH")
        signature=fingerprint(conn)
        if signature!=entry["schema_fingerprint"]:
            raise RuntimeError("EXT_SCHEMA_FINGERPRINT_MISMATCH")
        applied=False
    seed=conn.execute("""SELECT seed_evidence_sha256,seeded_historical_micro_cny,seeded_unsettled_holds_micro_cny
        FROM cny_provider_ledger WHERE ledger_id=%s""",(ledger.LEDGER,)).fetchone()
    if not seed or (seed["seed_evidence_sha256"],seed["seeded_historical_micro_cny"],seed["seeded_unsettled_holds_micro_cny"])!=(RECEIPT_SHA,1841022,287757):
        raise RuntimeError("EXT_HISTORY_SEED_MISMATCH")
    reconcile_legacy_syncraft(conn,verify_only=verify_only)
    return {"applied":applied,"version":VERSION,"script_sha256":sha,"schema_fingerprint":signature,
            "alembic_version":rev[0]["version_num"],"budget":ledger.summary(conn)}


M3_VERSION = "ext_0002_m3_cloud_profiles_and_boltz_jobs"
M3_TABLES = ("m3_cloud_server_profile", "m3_cloud_boltz_plan", "m3_cloud_boltz_job")


def verify_or_apply_m3(conn, *, verify_only=False):
    conn.execute("SET LOCAL search_path TO public, pg_catalog")
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (M3_VERSION,))
    if [row["version_num"] for row in conn.execute("SELECT version_num FROM alembic_version").fetchall()] != ["0034_research_management"]:
        raise RuntimeError("M3_BASE_REVISION_MISMATCH")
    raw = (FILES / (M3_VERSION + ".sql")).read_bytes().replace(b"\r\n", b"\n")
    sha = hashlib.sha256(raw).hexdigest()
    row = conn.execute("SELECT script_sha256,schema_fingerprint FROM assign_extension_migrations WHERE version=%s",
                       (M3_VERSION,)).fetchone()
    if row is None:
        if verify_only:
            raise RuntimeError("M3_EXTENSION_REQUIRED")
        conn.execute(raw.decode("utf-8"), prepare=False)
        current = fingerprint(conn, M3_TABLES)
        conn.execute("INSERT INTO assign_extension_migrations(version,script_sha256,schema_fingerprint) VALUES(%s,%s,%s)",
                     (M3_VERSION, sha, current))
        return {"version": M3_VERSION, "applied": True, "schema_fingerprint": current}
    current = fingerprint(conn, M3_TABLES)
    if row["script_sha256"] != sha or row["schema_fingerprint"] != current:
        raise RuntimeError("M3_EXTENSION_SCHEMA_DRIFT")
    return {"version": M3_VERSION, "applied": False, "schema_fingerprint": current}


def main():
    import argparse
    import psycopg
    from psycopg.rows import dict_row

    parser=argparse.ArgumentParser(description="Apply or check the additive ASSIGN PostgreSQL extension")
    action=parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--apply",action="store_true")
    action.add_argument("--check",action="store_true")
    parser.add_argument("--m3", action="store_true", help="Use the independently versioned M3 extension")
    parser.add_argument("--port",type=int,required=True)
    parser.add_argument("--database",required=True)
    parser.add_argument("--user",required=True)
    args=parser.parse_args()
    with psycopg.connect(host="127.0.0.1",port=args.port,dbname=args.database,user=args.user,
                         row_factory=dict_row,connect_timeout=5) as conn:
        if args.check:
            conn.execute("SET TRANSACTION READ ONLY")
        operation = verify_or_apply_m3 if args.m3 else verify_or_apply
        result=operation(conn,verify_only=args.check)
    print(json.dumps(result,ensure_ascii=False,sort_keys=True))


if __name__=="__main__":
    main()
