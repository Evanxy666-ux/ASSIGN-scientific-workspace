"""Independent local planner process; unconfigured providers remain disabled."""
import argparse
import time
import json
import psycopg
from datetime import datetime, timezone
from ..backend.config import Settings
from ..backend.db import Database
from ..backend.agent_bridge import service,reconcile_pending
from ..providers.base import ProviderDisabled
from ..backend.runtime_recovery import gate_status, managed_runtime, runtime_role_lease
from ..backend.runtime_health import RuntimeHeartbeat
from ..runtime_windows import LockBusy


def process_once(settings):
    if not gate_status()['allowed']:
        return []
    # Retain the gate through the decision, provider call and tool dispatch,
    # including nested checkpoint transactions. A check then release would race
    # the lifecycle controller just like the original idle-state observation.
    from ..backend.app_drain import try_shared
    with Database(settings).transaction() as drain_connection:
        if not try_shared(drain_connection) or not gate_status()['allowed']:
            return []
        return _process_once(settings)


def _process_once(settings):
    if not gate_status()['allowed']:
        return []
    db=Database(settings)
    with db.transaction() as conn:
        rows=conn.execute("""SELECT a.research_id,a.state,a.revision,
            a.snapshot->'tool_authorization'->'allowed_tools' AS allowed_tools
            FROM assign_agent_checkpoints a JOIN researches r ON r.id::text=a.research_id
            WHERE a.state IN ('READY','MODEL_COMPLETED','TOOL_INTENT','PAUSED_TOOL_UNKNOWN')""").fetchall()
    results=[]
    for row in rows:
        if not gate_status()['allowed']:
            break
        try:
            from ..backend.agent_preflight import TOOLS
            if row['state']=='READY' and TOOLS.intersection(row['allowed_tools'] or ()):
                from ..backend.scientific_preflight import latest
                with db.transaction() as conn:
                    preparation=latest(conn,row['research_id'])
                if preparation and preparation['status'] in ('QUEUED','RUNNING'):
                    # Wait without consuming a model call while the CPU Worker gathers sources.
                    continue
            if row['state'] in {'TOOL_INTENT','PAUSED_TOOL_UNKNOWN'}:
                # Recovery cannot invoke a model or repeat the tool. A recovered
                # READY checkpoint is deliberately left for a later poll.
                result=reconcile_pending(settings,row['research_id'])
            else:
                from ..backend.planner_runtime import get_planner_runtime, pause_for_review
                runtime=get_planner_runtime()
                try:
                    provider=runtime.provider(settings,row['research_id']) if runtime.enabled else None
                except ProviderDisabled as error:
                    result=pause_for_review(settings,row['research_id'],error,
                        expected_revision=row['revision'],expected_state=row['state'])
                else:
                    result=service(settings,row['research_id'],provider=provider).step(row['research_id'])
            results.append({'research_id':row['research_id'],'status':result['status']})
        except Exception as error:
            print('AGENT_REVIEW_REQUIRED:'+type(error).__name__,flush=True)
            results.append({'research_id':row['research_id'],'status':'REVIEW_REQUIRED','error_class':type(error).__name__})
    return results

def serve(settings,once=False):
    delay=3
    runtime_heartbeat=None
    try:
        while True:
            try:
                if managed_runtime():
                    if runtime_heartbeat is None:
                        runtime_heartbeat=RuntimeHeartbeat(Database(settings),'agent')
                    runtime_heartbeat.start()
                process_once(settings)
                if delay!=3:print(json.dumps({'time':datetime.now(timezone.utc).isoformat(),'event':'AGENT_DATABASE_RECONNECTED'}),flush=True)
                delay=3
            except psycopg.OperationalError as error:
                print(json.dumps({'time':datetime.now(timezone.utc).isoformat(),'event':'AGENT_DATABASE_UNAVAILABLE','error_class':type(error).__name__,'retry_seconds':delay}),flush=True)
                if once:raise
                time.sleep(delay);delay=min(30,delay*2);continue
            if once:return
            time.sleep(3)
    finally:
        if runtime_heartbeat is not None:
            try:
                runtime_heartbeat.stop()
            except psycopg.OperationalError:
                print('AGENT_STOPPED_DATABASE_UNAVAILABLE_HEARTBEAT_WILL_EXPIRE',flush=True)


def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('--once',action='store_true');args=parser.parse_args(argv)
    try:
        with runtime_role_lease('agent'):
            settings=Settings.environment()
            if settings.instance_mode == 'local-review':
                return 0
            from ..backend.provider_bootstrap import bootstrap_provider_runtime
            print(json.dumps({'event':'PROVIDER_RUNTIME_BOOTSTRAP',**bootstrap_provider_runtime(Database(settings))}),flush=True)
            serve(settings,once=args.once)
    except LockBusy:
        print(json.dumps({'event':'RUNTIME_ROLE_ALREADY_RUNNING','role':'agent'}),flush=True)
    return 0

if __name__=='__main__':main()
