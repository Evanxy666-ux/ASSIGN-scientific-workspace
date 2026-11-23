"""Versioned public annotation tasks on the existing queue; no approvals added."""
from alembic import op

revision='0020_target_annotation_tasks'
down_revision='0019_provider_allowance_chain'
branch_labels=None
depends_on=None


def upgrade():
    op.execute('''
      ALTER TABLE runs DROP CONSTRAINT runs_recipe_check;
      ALTER TABLE runs ADD CHECK(recipe IN ('REPLAY_A','LOCAL_PROFILE','LITERATURE_SEARCH','CONTACT_RECHECK',
        'SCIENCE_EVALUATION_V1','SYNCRAFT_PROPOSAL','HANDOFF_LOCAL_PREFLIGHT','PUBLIC_TARGET_ANNOTATION_V1'));
      ALTER TABLE runs DROP CONSTRAINT runs_evidence_scope_check;
      ALTER TABLE runs ADD CHECK(evidence_scope IN ('HISTORICAL_REPLAY','NEW_LOCAL_CPU','PUBLIC_LITERATURE',
        'NEW_CONTACTS_HISTORICAL_POSE','SCIENTIFIC_EVALUATION','GENERATION_PROPOSAL','LOCAL_EVALUATION_PREFLIGHT','PUBLIC_TARGET_ANNOTATION'));
      CREATE TABLE target_annotation_tasks (
        approval_id uuid PRIMARY KEY REFERENCES approvals(id),
        research_id uuid NOT NULL REFERENCES researches(id),
        run_id uuid NOT NULL UNIQUE REFERENCES runs(id),
        task_id uuid NOT NULL UNIQUE REFERENCES tasks(id),
        binding_sha256 text NOT NULL CHECK(length(binding_sha256)=64), binding jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
      );
      CREATE FUNCTION protect_target_annotation_binding() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN RAISE EXCEPTION 'TARGET_ANNOTATION_BINDING_IMMUTABLE'; END $$;
      CREATE TRIGGER target_annotation_binding_immutable BEFORE UPDATE OR DELETE ON target_annotation_tasks
        FOR EACH ROW EXECUTE FUNCTION protect_target_annotation_binding();
    ''')


def downgrade():
    raise RuntimeError('Restore paired database/code backup; preserve public acquisition records')
