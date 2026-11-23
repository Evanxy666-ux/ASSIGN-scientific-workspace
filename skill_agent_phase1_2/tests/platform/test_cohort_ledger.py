"""A synthetic, disposable cohort with a different target and chemical identity."""
from uuid import uuid4

from skill_agent_phase1_2.backend import execution_accounting as accounting
from skill_agent_phase1_2.backend.db import event
from skill_agent_phase1_2.tests.platform.test_candidate_selection import screening
from skill_agent_phase1_2.tests.platform.test_platform import client, database, post
from skill_agent_phase1_2.tests.platform.test_prospective_execution import prepared


def test_unlaunched_preview_and_recovery_use_the_existing_run(client,database,prepared):
    study=prepared
    body={'molecule_ids':study.body['molecule_ids'],'maximum_job_seconds':14400}
    with database.transaction() as conn:
        assert conn.execute("select current_schema() as name").fetchone()['name'].startswith('test_platform_')
        conn.execute("""update input_batches set kind='MOLECULES' where research_id=%s and kind='FIXTURE'
            and id=(select batch_id from molecules where id=%s)""",(study.rid,body['molecule_ids'][0]))
    versions=client.get(f'/api/v1/researches/{study.rid}/prospective-protocols/cohorts')
    assert versions.status_code==200
    assert any(row['identity_count']==1 for row in versions.json()['items'])
    def preview():
        response=post(client,study.path+'/preview',body)
        assert response.status_code==200,response.text
        return response.json()
    initial=preview()
    assert initial['new_job_ceiling']==3 and not initial['existing_slots']
    with database.transaction() as conn:
        event(conn,study.run['id'],'USER_PREDICTION_LAUNCHED',{'fixture':'offline event only'})
    occupied=preview()
    assert occupied['new_job_ceiling']==0 and occupied['new_seconds_ceiling']==0
    assert [s['seed'] for s in sorted(occupied['existing_slots'],key=lambda x:x['seed'])]==[17,29,43]
    assert all(s['original_run_id']==str(study.run['id']) for s in occupied['existing_slots'])
    with database.transaction() as conn:
        # A newer imported version may assign a fresh registry UUID to the identical compound.
        current=str(uuid4())
        aliases=[{**s,'molecule_id':current} for s in initial['items']]
        assert {s['molecule_id'] for s in accounting.cohort_occupancy(conn,study.rid,study.pid,aliases)}=={current}
        stereoisomer=[{**s,'identity_hash':'a'*64} for s in aliases]
        assert not accounting.cohort_occupancy(conn,study.rid,study.pid,stereoisomer)
        event(conn,study.run['id'],'OWNER_LAUNCH_REPLACED_BEFORE_TRANSFER',{'fixture':'offline event only'})
    fresh=preview()
    assert fresh['new_job_ceiling']==3 and fresh['reservations_created']==0
