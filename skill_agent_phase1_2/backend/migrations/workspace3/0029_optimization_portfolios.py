"""Portfolio scope, verified parentage and links to existing Worker tasks."""
from alembic import op

revision = '0029_optimization_portfolios'
down_revision = '0028_candidate_selection'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
      CREATE TABLE optimization_portfolios (
        id uuid PRIMARY KEY, research_id uuid NOT NULL REFERENCES researches(id),
        decision_id uuid NOT NULL REFERENCES candidate_selection_decisions(id),
        approval_id uuid NOT NULL UNIQUE REFERENCES approvals(id),
        supersedes_id uuid REFERENCES optimization_portfolios(id),
        contract jsonb NOT NULL, sha256 text NOT NULL CHECK(length(sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(research_id,sha256)
      );
      CREATE TABLE portfolio_parents (
        portfolio_id uuid NOT NULL REFERENCES optimization_portfolios(id), molecule_id uuid NOT NULL REFERENCES molecules(id),
        batch_id uuid UNIQUE REFERENCES syncraft_batches(id), payload jsonb NOT NULL,
        sha256 text NOT NULL CHECK(length(sha256)=64), PRIMARY KEY(portfolio_id,molecule_id)
      );
      CREATE TABLE portfolio_child_origins (
        portfolio_id uuid NOT NULL, parent_id uuid NOT NULL,
        derivative_record_id text NOT NULL REFERENCES derivative_records(id),
        canonical_record_id text NOT NULL REFERENCES derivative_records(id),
        identity_hash text NOT NULL CHECK(length(identity_hash)=64),
        batch_id uuid NOT NULL, ordinal integer NOT NULL, payload jsonb NOT NULL, sha256 text NOT NULL CHECK(length(sha256)=64),
        PRIMARY KEY(portfolio_id,parent_id,derivative_record_id), UNIQUE(batch_id,ordinal),
        FOREIGN KEY(portfolio_id,parent_id) REFERENCES portfolio_parents(portfolio_id,molecule_id),
        FOREIGN KEY(batch_id,ordinal) REFERENCES syncraft_batch_attempts(batch_id,ordinal)
      );
      CREATE TABLE portfolio_evaluation_bindings (
        portfolio_id uuid NOT NULL REFERENCES optimization_portfolios(id), parent_id uuid NOT NULL,
        derivative_record_id text NOT NULL, task_id uuid NOT NULL UNIQUE REFERENCES tasks(id),
        scientific_key text NOT NULL UNIQUE CHECK(length(scientific_key)=64), evaluation_key text NOT NULL,
        payload jsonb NOT NULL, sha256 text NOT NULL CHECK(length(sha256)=64),
        PRIMARY KEY(portfolio_id,evaluation_key), FOREIGN KEY(portfolio_id,parent_id,derivative_record_id)
          REFERENCES portfolio_child_origins(portfolio_id,parent_id,derivative_record_id)
      );
      CREATE TRIGGER immutable_portfolio BEFORE UPDATE OR DELETE ON optimization_portfolios
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_portfolio_parent BEFORE UPDATE OR DELETE ON portfolio_parents
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_portfolio_origin BEFORE UPDATE OR DELETE ON portfolio_child_origins
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_portfolio_eval BEFORE UPDATE OR DELETE ON portfolio_evaluation_bindings
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
    """)


def downgrade():
    raise RuntimeError('Retain immutable portfolio decisions and task bindings')
