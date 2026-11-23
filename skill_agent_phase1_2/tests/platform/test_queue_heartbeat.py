"""Real isolated PostgreSQL concurrency; no external runtime or job execution."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime,timezone
from threading import Event
import json
import time
from uuid import uuid4

import pytest

from skill_agent_phase1_2.backend import queue,runtime_health
from skill_agent_phase1_2.backend.config import PLATFORM_ROOT
from skill_agent_phase1_2.backend.db import Database,json_value
from skill_agent_phase1_2.tests.platform.test_platform import database,queued


@pytest.mark.parametrize('outcome',['claim','reject','stopped','capability_revoked'])
def test_slow_guard_allows_real_heartbeat_and_serializes_worker(database,monkeypatch,outcome):
    db=database;queued(db);queued(db)
    worker=queue.register_worker(db);entered=Event();release=Event()
    monkeypatch.setattr(queue,'gate_status',lambda:{'allowed':True})
    folder=PLATFORM_ROOT/'t'/('heartbeat_claim_'+uuid4().hex);folder.mkdir(parents=True)
    monkeypatch.setattr(runtime_health,'RUNTIME',folder)
    monkeypatch.setattr(runtime_health,'process_identity',lambda pid:{'pid':pid,'created':1,'executable':'SYNTHETIC'})
    for key,value in {'ASSIGN_INSTANCE_ID':'SYNTHETIC','ASSIGN_BOOT_ID':'SYNTHETIC','ASSIGN_PROCESS_ROLE':'worker'}.items():
        monkeypatch.setenv(key,value)
    def guard(conn,task):
        entered.set();assert release.wait(10)
        return outcome!='reject'
    monkeypatch.setattr(queue,'_exact_batch_claim_ready',guard)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending=pool.submit(queue.claim,db,worker)
        try:
            assert entered.wait(5)
            # A second runnable run exists: same-worker serialization must
            # return without claiming it while the first guard is waiting.
            assert pool.submit(queue.claim,db,worker).result(timeout=3) is None
            pulse=pool.submit(runtime_health.RuntimeHeartbeat(db,'worker',worker_id=worker).pulse)
            pulse.result(timeout=3)
            observed=json.loads((folder/'heartbeats/worker.json').read_text())
            with db.transaction() as conn:
                row=conn.execute('SELECT * FROM workers WHERE id=%s',(worker,)).fetchone()
                assert (datetime.now(timezone.utc)-row['heartbeat_at']).total_seconds()<3
                assert conn.execute('SELECT count(*) n FROM task_attempts').fetchone()['n']==0
                if outcome=='stopped':conn.execute("UPDATE workers SET status='STOPPED' WHERE id=%s",(worker,))
                if outcome=='capability_revoked':conn.execute('UPDATE workers SET capabilities=%s WHERE id=%s',(json_value([]),worker))
            assert observed['worker_id']==worker
        finally:
            release.set()
        task=pending.result(timeout=5)
    with db.transaction() as conn:
        attempts=conn.execute('SELECT count(*) n FROM task_attempts').fetchone()['n']
        assert attempts==(1 if outcome=='claim' else 0)
        assert conn.execute('SELECT count(*) n FROM external_jobs').fetchone()['n']==0
        if outcome=='claim':
            assert task['fence']==1 and task['attempt_count']==1
            assert conn.execute('SELECT status FROM workers WHERE id=%s',(worker,)).fetchone()['status']=='BUSY'
        else:assert task is None


def test_slow_guard_does_not_spend_the_configured_lease(database,monkeypatch):
    db=Database(replace(database.settings,lease_seconds=1));queued(db)
    worker=queue.register_worker(db)
    monkeypatch.setattr(queue,'gate_status',lambda:{'allowed':True})
    def guard(conn,task):
        time.sleep(1.2)
        return True
    monkeypatch.setattr(queue,'_exact_batch_claim_ready',guard)
    task=queue.claim(db,worker)
    assert (task['lease_until']-task['heartbeat_at']).total_seconds()==1
    assert (task['lease_until']-datetime.now(timezone.utc)).total_seconds()>.65
    with db.transaction() as conn:
        heartbeat=conn.execute('SELECT heartbeat_at FROM workers WHERE id=%s',(worker,)).fetchone()['heartbeat_at']
        assert (datetime.now(timezone.utc)-heartbeat).total_seconds()<.5


def test_two_workers_cannot_claim_one_task_during_slow_guard(database,monkeypatch):
    queued(database);workers=[queue.register_worker(database) for _ in range(2)]
    entered=Event();release=Event()
    monkeypatch.setattr(queue,'gate_status',lambda:{'allowed':True})
    def guard(conn,task):
        entered.set();assert release.wait(10);return True
    monkeypatch.setattr(queue,'_exact_batch_claim_ready',guard)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first=pool.submit(queue.claim,database,workers[0])
        try:
            assert entered.wait(5)
            assert pool.submit(queue.claim,database,workers[1]).result(timeout=3) is None
        finally:release.set()
        assert first.result(timeout=5)['attempt_count']==1
    with database.transaction() as conn:
        assert conn.execute('SELECT count(*) n FROM task_attempts').fetchone()['n']==1


@pytest.mark.parametrize('expires',[False,True])
def test_waiting_task_renewal_does_not_block_process_heartbeat_or_revive_expired_lease(database,monkeypatch,expires):
    db=Database(replace(database.settings,lease_seconds=1 if expires else 90));queued(db)
    worker=queue.register_worker(db)
    monkeypatch.setattr(queue,'gate_status',lambda:{'allowed':True})
    task=queue.claim(db,worker)
    folder=PLATFORM_ROOT/'t'/('heartbeat_lease_'+uuid4().hex);folder.mkdir(parents=True)
    monkeypatch.setattr(runtime_health,'RUNTIME',folder)
    monkeypatch.setattr(runtime_health,'process_identity',lambda pid:{'pid':pid,'created':1,'executable':'SYNTHETIC'})
    for key,value in {'ASSIGN_INSTANCE_ID':'SYNTHETIC','ASSIGN_BOOT_ID':'SYNTHETIC','ASSIGN_PROCESS_ROLE':'worker'}.items():
        monkeypatch.setenv(key,value)
    with ThreadPoolExecutor(max_workers=2) as pool:
        with db.transaction() as lock:
            lock.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE',(task['id'],)).fetchone()
            pending=pool.submit(queue.heartbeat,db,task)
            # Confirm the lease renewal reached its database lock wait before
            # checking that an independent process heartbeat still commits.
            deadline=time.monotonic()+3
            while time.monotonic()<deadline:
                lock.execute('SELECT pg_stat_clear_snapshot()')
                waiting=lock.execute("SELECT 1 FROM pg_stat_activity WHERE pid<>pg_backend_pid() AND wait_event_type='Lock' AND query LIKE 'SELECT id FROM tasks WHERE id=%% FOR UPDATE'").fetchone()
                if waiting:break
                time.sleep(.02)
            assert waiting is not None
            pool.submit(runtime_health.RuntimeHeartbeat(db,'worker',worker_id=worker).pulse).result(timeout=2)
            assert (folder/'heartbeats/worker.json').is_file()
            if expires:time.sleep(1.1)
        assert pending.result(timeout=3) is (not expires)
    with db.transaction() as conn:
        row=conn.execute('SELECT * FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        if expires:assert row['lease_until']==task['lease_until']
        else:assert row['lease_until']>=task['lease_until']
        assert row['fence']==task['fence'] and row['attempt_count']==1


def test_fence_waiting_on_unchanged_row_does_not_accept_expired_lease(database,monkeypatch):
    db=Database(replace(database.settings,lease_seconds=1));queued(db)
    monkeypatch.setattr(queue,'gate_status',lambda:{'allowed':True})
    worker=queue.register_worker(db);task=queue.claim(db,worker);entered=Event()
    def check():
        with db.transaction() as conn:
            entered.set()
            with pytest.raises(queue.LostLease):queue.fenced(conn,task)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with db.transaction() as lock:
            lock.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE',(task['id'],)).fetchone()
            future=pool.submit(check);assert entered.wait(2);time.sleep(1.2)
        future.result(timeout=3)


def test_idle_claim_refresh_preserves_stopped_and_running_worker(database,monkeypatch):
    db=database;queued(db);worker=queue.register_worker(db)
    monkeypatch.setattr(queue,'gate_status',lambda:{'allowed':True})
    task=queue.claim(db,worker)
    assert queue.claim(db,worker) is None
    with db.transaction() as conn:
        assert conn.execute('SELECT status FROM workers WHERE id=%s',(worker,)).fetchone()['status']=='BUSY'
        conn.execute("UPDATE tasks SET status='COMPLETED' WHERE id=%s",(task['id'],))
    assert queue.claim(db,worker) is None
    with db.transaction() as conn:
        assert conn.execute('SELECT status FROM workers WHERE id=%s',(worker,)).fetchone()['status']=='IDLE'
        conn.execute("UPDATE workers SET status='STOPPED' WHERE id=%s",(worker,))
    assert queue.claim(db,worker) is None
    with db.transaction() as conn:
        assert conn.execute('SELECT status FROM workers WHERE id=%s',(worker,)).fetchone()['status']=='STOPPED'
