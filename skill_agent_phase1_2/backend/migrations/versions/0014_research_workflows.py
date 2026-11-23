"""Add manual external handoffs and immutable evaluation plans; preserve all runs."""
from alembic import op

revision = '0014_research_workflows'
down_revision = '0013_scientific_eligibility'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
      CREATE TABLE external_handoffs (
        id uuid PRIMARY KEY, research_id uuid NOT NULL REFERENCES researches(id),
        molecule_id uuid NOT NULL REFERENCES molecules(id), request_fingerprint text NOT NULL,
        manifest jsonb NOT NULL, manifest_sha256 text NOT NULL, export_files jsonb NOT NULL,
        state text NOT NULL CHECK (state IN ('DRAFT','EXPORTED','WAITING_EXTERNAL_DRUGCLIP_RESULT',
          'RESULT_IMPORTED','QUERY_BINDING_VERIFIED','TARGET_QUALIFICATION','READY','HOLD')),
        version integer NOT NULL DEFAULT 1, hold_reasons jsonb NOT NULL DEFAULT '[]',
        qualification jsonb, continuation jsonb,
        created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE(research_id,request_fingerprint)
      );
      CREATE TABLE external_handoff_results (
        id uuid PRIMARY KEY, handoff_id uuid NOT NULL UNIQUE REFERENCES external_handoffs(id),
        source_input_id uuid NOT NULL REFERENCES input_batches(id),
        query_receipt_input_id uuid REFERENCES input_batches(id),
        binding_sha256 text NOT NULL, payload jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
      );
      CREATE TABLE external_handoff_events (
        id bigserial PRIMARY KEY, handoff_id uuid NOT NULL REFERENCES external_handoffs(id),
        version integer NOT NULL, state text NOT NULL, kind text NOT NULL, payload jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(handoff_id,version)
      );
      CREATE TABLE evaluation_plans (
        id uuid PRIMARY KEY, research_id uuid NOT NULL REFERENCES researches(id),
        kind text NOT NULL CHECK(kind IN ('B1_SINGLE_SEED','FORMAL_C_THREE_SEED')),
        plan jsonb NOT NULL, plan_sha256 text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(research_id,plan_sha256)
      );
      CREATE FUNCTION reject_research_record_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN RAISE EXCEPTION 'IMMUTABLE_RESEARCH_RECORD'; END $$;
      CREATE TRIGGER immutable_evaluation_plan BEFORE UPDATE OR DELETE ON evaluation_plans
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_handoff_result BEFORE UPDATE OR DELETE ON external_handoff_results
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_handoff_event BEFORE UPDATE OR DELETE ON external_handoff_events
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE FUNCTION protect_handoff_request() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF TG_OP = 'DELETE' OR NEW.id IS DISTINCT FROM OLD.id
          OR NEW.research_id IS DISTINCT FROM OLD.research_id OR NEW.molecule_id IS DISTINCT FROM OLD.molecule_id
          OR NEW.manifest IS DISTINCT FROM OLD.manifest OR NEW.manifest_sha256 IS DISTINCT FROM OLD.manifest_sha256
          OR NEW.export_files IS DISTINCT FROM OLD.export_files OR NEW.request_fingerprint IS DISTINCT FROM OLD.request_fingerprint
          OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
          RAISE EXCEPTION 'IMMUTABLE_HANDOFF_REQUEST';
        END IF;
        RETURN NEW;
      END $$;
      CREATE TRIGGER immutable_handoff_request BEFORE UPDATE OR DELETE ON external_handoffs
        FOR EACH ROW EXECUTE FUNCTION protect_handoff_request();
    """)


def downgrade():
    raise RuntimeError('PRESERVE_MANUAL_HANDOFF_AND_PLAN_PROVENANCE')
