"""Prospective verified-query paired evidence for each research and parent."""
from alembic import op

revision='0031_candidate_target_pairs'
down_revision='0030_portfolio_reports'
branch_labels=None
depends_on=None


def upgrade():
    op.execute("""
      CREATE TABLE candidate_target_pairs (
        id uuid PRIMARY KEY, research_id uuid NOT NULL REFERENCES researches(id),
        molecule_id uuid NOT NULL REFERENCES molecules(id), sha256 text NOT NULL CHECK(length(sha256)=64),
        payload jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(research_id,molecule_id,sha256)
      );
      CREATE TRIGGER immutable_candidate_target_pairs BEFORE UPDATE OR DELETE ON candidate_target_pairs
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
    """)


def downgrade():
    raise RuntimeError('Preserve registered target-pair provenance; roll back the application.')
