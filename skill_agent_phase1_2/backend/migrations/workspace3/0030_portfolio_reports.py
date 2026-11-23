"""Immutable observations for consistent bilingual portfolio downloads."""
from alembic import op

revision = '0030_portfolio_reports'
down_revision = '0029_optimization_portfolios'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE portfolio_reports (
        snapshot_id text PRIMARY KEY CHECK(length(snapshot_id)=64),
        research_id uuid NOT NULL REFERENCES researches(id),
        portfolio_id uuid NOT NULL REFERENCES optimization_portfolios(id),
        payload jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
        CREATE TRIGGER immutable_portfolio_reports BEFORE UPDATE OR DELETE ON portfolio_reports
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();""")


def downgrade():
    raise RuntimeError('Keep scientific report history; roll back application code')
