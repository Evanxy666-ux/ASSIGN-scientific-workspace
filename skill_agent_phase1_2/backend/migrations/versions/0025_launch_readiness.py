"""Append-only maintenance reviews and one-use launch observations; no new grant."""
from alembic import op

revision = '0025_launch_readiness'
down_revision = '0024_research_compiler'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''
      CREATE TABLE implementation_compatibility_reviews (
        id uuid PRIMARY KEY REFERENCES approvals(id), root_id uuid NOT NULL REFERENCES research_execution_roots(id),
        artifact_id uuid NOT NULL REFERENCES artifacts(id), task_ids uuid[] NOT NULL,
        binding jsonb NOT NULL, binding_sha256 text NOT NULL CHECK(length(binding_sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(root_id,artifact_id),
        CHECK(cardinality(task_ids) BETWEEN 1 AND 3)
      );
      CREATE TABLE research_launch_readiness (
        id uuid PRIMARY KEY, root_id uuid NOT NULL REFERENCES research_execution_roots(id),
        generation bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
        slot_id text NOT NULL, task_id uuid NOT NULL REFERENCES tasks(id),
        approval_id uuid NOT NULL REFERENCES approvals(id),
        binding jsonb NOT NULL, binding_sha256 text NOT NULL CHECK(length(binding_sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(task_id,binding_sha256),
        FOREIGN KEY(root_id,slot_id) REFERENCES research_gpu_children(root_id,slot_id)
      );
      CREATE TABLE research_launch_consumptions (
        ticket_id uuid PRIMARY KEY REFERENCES research_launch_readiness(id),
        task_id uuid NOT NULL UNIQUE REFERENCES tasks(id), execution_id uuid NOT NULL,
        worker_id uuid NOT NULL REFERENCES workers(id), fence bigint NOT NULL,
        binding jsonb NOT NULL, binding_sha256 text NOT NULL CHECK(length(binding_sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now()
      );
      CREATE TRIGGER immutable_implementation_compatibility BEFORE UPDATE OR DELETE ON implementation_compatibility_reviews
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_launch_readiness BEFORE UPDATE OR DELETE ON research_launch_readiness
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_launch_consumption BEFORE UPDATE OR DELETE ON research_launch_consumptions
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
    ''')


def downgrade():
    raise RuntimeError('Preserve implementation reviews and launch observation history')
