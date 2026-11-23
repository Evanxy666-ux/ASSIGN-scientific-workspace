"""One durable local preflight per verified external handoff; no GPU execution."""
from alembic import op

revision = '0017_handoff_continuation'
down_revision = '0016_source_authority'
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().exec_driver_sql('''
      ALTER TABLE runs DROP CONSTRAINT runs_recipe_check;
      ALTER TABLE runs ADD CHECK(recipe IN ('REPLAY_A','LOCAL_PROFILE','LITERATURE_SEARCH','CONTACT_RECHECK',
        'SCIENCE_EVALUATION_V1','SYNCRAFT_PROPOSAL','HANDOFF_LOCAL_PREFLIGHT'));
      ALTER TABLE runs DROP CONSTRAINT runs_evidence_scope_check;
      ALTER TABLE runs ADD CHECK(evidence_scope IN ('HISTORICAL_REPLAY','NEW_LOCAL_CPU','PUBLIC_LITERATURE',
        'NEW_CONTACTS_HISTORICAL_POSE','SCIENTIFIC_EVALUATION','GENERATION_PROPOSAL','LOCAL_EVALUATION_PREFLIGHT'));
      INSERT INTO target_policies(id,version,target_accession,status,policy) VALUES
       ('handoff-local-evaluation-preflight-v1','1.0','REGISTERED_TARGET_PANEL','LOCAL_ONLY',
        '{"recipe":"HANDOFF_LOCAL_PREFLIGHT","external_submission_authorized":false,"new_prediction_performed":false}');
      CREATE TABLE external_handoff_continuations (
        handoff_id uuid PRIMARY KEY REFERENCES external_handoffs(id),
        run_id uuid NOT NULL UNIQUE REFERENCES runs(id), task_id uuid NOT NULL UNIQUE REFERENCES tasks(id),
        approval_id uuid NOT NULL REFERENCES approvals(id), binding_sha256 text NOT NULL CHECK(length(binding_sha256)=64),
        binding jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
      );
      CREATE TRIGGER immutable_handoff_continuation BEFORE UPDATE OR DELETE ON external_handoff_continuations
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
    ''')


def downgrade():
    raise RuntimeError('PRESERVE_HANDOFF_CONTINUATION_HISTORY')
