"""Bounded observation metadata and immutable accepted-molecule display aliases."""
from alembic import op

revision = '0027_reconciliation_aliases'
down_revision = '0026_historical_evidence_reuse'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''
      ALTER TABLE assign_cloud_attempts
        ADD COLUMN reconciliation_policy_version text,
        ADD COLUMN reconciliation_started_at timestamptz,
        ADD COLUMN reconciliation_deadline_at timestamptz,
        ADD COLUMN last_reconcile_at timestamptz,
        ADD COLUMN reconciliation_queries integer NOT NULL DEFAULT 0 CHECK(reconciliation_queries >= 0),
        ADD COLUMN reconciliation_failures integer NOT NULL DEFAULT 0 CHECK(reconciliation_failures >= 0);
      ALTER TABLE assign_cloud_attempts DROP CONSTRAINT IF EXISTS assign_cloud_attempts_queries_check;
      ALTER TABLE assign_cloud_attempts ADD CONSTRAINT assign_cloud_attempts_queries_check CHECK(queries >= 0);
      CREATE TABLE derivative_identity_aliases (
        full_inchikey text PRIMARY KEY,
        product_identity_hash text NOT NULL CHECK(length(product_identity_hash)=64),
        product_identity jsonb NOT NULL,
        origin_parent_id text NOT NULL,
        origin_parent_identity_hash text NOT NULL CHECK(length(origin_parent_identity_hash)=64),
        accepted_ordinal integer NOT NULL CHECK(accepted_ordinal > 0),
        display_alias text NOT NULL UNIQUE,
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE(origin_parent_identity_hash,accepted_ordinal)
      );
      CREATE TRIGGER immutable_derivative_identity_aliases BEFORE UPDATE OR DELETE ON derivative_identity_aliases
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TABLE derivative_display_aliases (
        derivative_record_id text PRIMARY KEY REFERENCES derivative_records(id),
        research_id uuid NOT NULL REFERENCES researches(id),
        parent_id text NOT NULL,
        parent_identity_hash text NOT NULL CHECK(length(parent_identity_hash)=64),
        product_identity_hash text NOT NULL CHECK(length(product_identity_hash)=64),
        full_inchikey text NOT NULL REFERENCES derivative_identity_aliases(full_inchikey),
        batch_id uuid NOT NULL REFERENCES syncraft_batches(id),
        accepted_at timestamptz NOT NULL,
        source_binding jsonb NOT NULL,
        source_binding_sha256 text NOT NULL CHECK(length(source_binding_sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now()
      );
      CREATE TRIGGER immutable_derivative_display_aliases BEFORE UPDATE OR DELETE ON derivative_display_aliases
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
    ''')


def downgrade():
    raise RuntimeError('Preserve observation history and molecular aliases; roll back compatible application code only')
