"""Immutable batch contracts and local outcomes; existing provider ledger only."""
from alembic import op

revision = '0021_syncraft_batches'
down_revision = '0020_target_annotation_tasks'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''
      ALTER TABLE runs DROP CONSTRAINT runs_recipe_check;
      ALTER TABLE runs ADD CHECK(recipe IN ('REPLAY_A','LOCAL_PROFILE','LITERATURE_SEARCH','CONTACT_RECHECK',
        'SCIENCE_EVALUATION_V1','SYNCRAFT_PROPOSAL','HANDOFF_LOCAL_PREFLIGHT','PUBLIC_TARGET_ANNOTATION_V1','SYNCRAFT_BATCH','SYNCRAFT_CATALOG'));
      CREATE TABLE syncraft_batches (
        id uuid PRIMARY KEY, research_id uuid NOT NULL REFERENCES researches(id),
        source_run_id uuid NOT NULL REFERENCES runs(id), pool_id uuid NOT NULL REFERENCES provider_budget_pools(id),
        contract_sha256 text NOT NULL CHECK(length(contract_sha256)=64), contract jsonb NOT NULL,
        approval_id uuid REFERENCES approvals(id), run_id uuid UNIQUE REFERENCES runs(id),
        status text NOT NULL DEFAULT 'PREPARED' CHECK(status IN
          ('PREPARED','QUEUED','RUNNING','STOPPED','NEEDS_REVIEW','COMPLETED','EXHAUSTED')),
        stop_reason text, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE(research_id,contract_sha256)
      );
      CREATE TABLE syncraft_batch_attempts (
        batch_id uuid NOT NULL REFERENCES syncraft_batches(id), ordinal integer NOT NULL CHECK(ordinal BETWEEN 1 AND 40),
        request_id text NOT NULL UNIQUE, request_sha256 text NOT NULL CHECK(length(request_sha256)=64),
        approval_id text NOT NULL UNIQUE REFERENCES provider_budget_scopes(approval_id),
        mode text NOT NULL CHECK(mode IN ('RULE_ENUMERATED_MODEL_SELECTED','LLM_PROPOSED_BOUNDED_EDIT')),
        binding jsonb NOT NULL, call_authorization jsonb NOT NULL,
        status text NOT NULL DEFAULT 'PLANNED' CHECK(status IN ('PLANNED','INTENT','UNKNOWN','PROCESSED')),
        outcome jsonb, created_at timestamptz NOT NULL DEFAULT now(), processed_at timestamptz,
        PRIMARY KEY(batch_id,ordinal), CHECK((status='PROCESSED')=(outcome IS NOT NULL))
      );
      ALTER TABLE provider_budget_calls ADD COLUMN batch_id uuid REFERENCES syncraft_batches(id);
      ALTER TABLE provider_budget_calls ADD COLUMN batch_ordinal integer;
      ALTER TABLE provider_budget_calls ADD CHECK((batch_id IS NULL)=(batch_ordinal IS NULL));
      ALTER TABLE provider_budget_calls ADD UNIQUE(batch_id,batch_ordinal);
      ALTER TABLE provider_budget_calls ADD FOREIGN KEY(batch_id,batch_ordinal)
        REFERENCES syncraft_batch_attempts(batch_id,ordinal);
      CREATE TABLE derivative_identity_claims (
        research_id uuid NOT NULL REFERENCES researches(id), identity_hash text NOT NULL CHECK(length(identity_hash)=64),
        derivative_record_id text NOT NULL REFERENCES derivative_records(id),
        batch_id uuid REFERENCES syncraft_batches(id), created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(research_id,identity_hash)
      );
      CREATE FUNCTION protect_syncraft_batch() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF TG_OP='DELETE' THEN RAISE EXCEPTION 'SYNCRAFT_BATCH_IMMUTABLE'; END IF;
        IF TG_TABLE_NAME='syncraft_batches' THEN
          IF (to_jsonb(NEW)-'approval_id'-'run_id'-'status'-'stop_reason'-'updated_at') IS DISTINCT FROM
             (to_jsonb(OLD)-'approval_id'-'run_id'-'status'-'stop_reason'-'updated_at') OR
             (OLD.approval_id IS NOT NULL AND OLD.approval_id IS DISTINCT FROM NEW.approval_id) OR
             (OLD.run_id IS NOT NULL AND OLD.run_id IS DISTINCT FROM NEW.run_id) THEN
            RAISE EXCEPTION 'SYNCRAFT_BATCH_CONTRACT_IMMUTABLE'; END IF;
        ELSIF TG_TABLE_NAME='syncraft_batch_attempts' THEN
          IF OLD.status='PROCESSED' OR
            (to_jsonb(NEW)-'status'-'outcome'-'processed_at') IS DISTINCT FROM
            (to_jsonb(OLD)-'status'-'outcome'-'processed_at') OR
            (OLD.status='UNKNOWN' AND NEW.status NOT IN ('UNKNOWN','PROCESSED')) OR
            (OLD.status='INTENT' AND NEW.status='PLANNED') THEN
            RAISE EXCEPTION 'SYNCRAFT_ATTEMPT_IMMUTABLE_OR_REPLAY'; END IF;
        ELSE RAISE EXCEPTION 'DERIVATIVE_IDENTITY_CLAIM_IMMUTABLE'; END IF;
        RETURN NEW;
      END $$;
      CREATE TRIGGER syncraft_batch_immutable BEFORE UPDATE OR DELETE ON syncraft_batches
        FOR EACH ROW EXECUTE FUNCTION protect_syncraft_batch();
      CREATE TRIGGER syncraft_attempt_immutable BEFORE UPDATE OR DELETE ON syncraft_batch_attempts
        FOR EACH ROW EXECUTE FUNCTION protect_syncraft_batch();
      CREATE TRIGGER derivative_identity_immutable BEFORE UPDATE OR DELETE ON derivative_identity_claims
        FOR EACH ROW EXECUTE FUNCTION protect_syncraft_batch();
    ''')


def downgrade():
    raise RuntimeError('Restore paired backup; preserve batch contracts and provider receipts')
