"""Immutable screening receipts, recommendations and user decisions."""
from alembic import op

revision = '0028_candidate_selection'
down_revision = '0027_reconciliation_aliases'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
      CREATE TABLE candidate_screening_receipts (
        id uuid PRIMARY KEY,
        research_id uuid NOT NULL REFERENCES researches(id),
        plan_id uuid NOT NULL REFERENCES evaluation_plans(id),
        payload jsonb NOT NULL,
        sha256 text NOT NULL CHECK(length(sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE(research_id,plan_id,sha256)
      );
      CREATE TABLE candidate_recommendations (
        id uuid PRIMARY KEY,
        research_id uuid NOT NULL REFERENCES researches(id),
        source_id uuid NOT NULL,
        snapshot_id text NOT NULL CHECK(length(snapshot_id)=64),
        stage text NOT NULL CHECK(stage IN ('EARLY','EVIDENCE_INFORMED')),
        payload jsonb NOT NULL,
        sha256 text NOT NULL CHECK(length(sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE(research_id,sha256)
      );
      CREATE TABLE candidate_selection_decisions (
        id uuid PRIMARY KEY,
        research_id uuid NOT NULL REFERENCES researches(id),
        source_id uuid NOT NULL,
        snapshot_id text NOT NULL CHECK(length(snapshot_id)=64),
        stage text NOT NULL CHECK(stage IN ('EARLY','EVIDENCE_INFORMED')),
        recommendation_id uuid REFERENCES candidate_recommendations(id),
        previous_decision_id uuid REFERENCES candidate_selection_decisions(id),
        payload jsonb NOT NULL,
        sha256 text NOT NULL CHECK(length(sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE(research_id,sha256)
      );
      CREATE UNIQUE INDEX candidate_decision_first ON candidate_selection_decisions(research_id,source_id,stage)
        WHERE previous_decision_id IS NULL;
      CREATE UNIQUE INDEX candidate_decision_successor ON candidate_selection_decisions(previous_decision_id)
        WHERE previous_decision_id IS NOT NULL;
      CREATE TRIGGER immutable_screening_receipts BEFORE UPDATE OR DELETE ON candidate_screening_receipts
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_candidate_recommendations BEFORE UPDATE OR DELETE ON candidate_recommendations
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_selection_decisions BEFORE UPDATE OR DELETE ON candidate_selection_decisions
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
    """)


def downgrade():
    raise RuntimeError('Preserve selection decision history and roll back application code only')
