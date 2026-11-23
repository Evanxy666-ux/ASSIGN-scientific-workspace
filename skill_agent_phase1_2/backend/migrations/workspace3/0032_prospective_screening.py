"""Immutable results of a research's pre-registered screening rules."""
from alembic import op

revision = '0032_prospective_screening'
down_revision = '0031_candidate_target_pairs'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE candidate_prospective_screenings (
            id uuid PRIMARY KEY, research_id uuid NOT NULL REFERENCES researches(id),
            policy_id text NOT NULL REFERENCES target_policies(id), payload jsonb NOT NULL,
            sha256 text NOT NULL CHECK(length(sha256)=64),
            created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(research_id,sha256)
        );
        CREATE TRIGGER immutable_prospective_screenings BEFORE UPDATE OR DELETE ON candidate_prospective_screenings
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
    """)


def downgrade():
    raise RuntimeError('Keep immutable evidence. Roll back the application.')
