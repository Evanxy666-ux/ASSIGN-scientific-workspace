"""Immutable objectives and bounded root resource contracts; no second cost ledger."""
from alembic import op

revision = '0023_research_execution'
down_revision = '0022_structure_exports'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''
      CREATE TABLE optimization_objectives (
        id uuid PRIMARY KEY, research_id uuid NOT NULL REFERENCES researches(id),
        mode text NOT NULL CHECK(mode IN ('ENGINEERING','PROPERTY','OFFTARGET')),
        contract jsonb NOT NULL, contract_sha256 text NOT NULL CHECK(length(contract_sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(research_id,contract_sha256)
      );
      CREATE TABLE research_execution_roots (
        id uuid PRIMARY KEY, research_id uuid NOT NULL REFERENCES researches(id),
        objective_id uuid NOT NULL REFERENCES optimization_objectives(id),
        source_run_id uuid NOT NULL REFERENCES runs(id), pool_id uuid NOT NULL REFERENCES provider_budget_pools(id),
        approval_id uuid NOT NULL UNIQUE REFERENCES approvals(id),
        contract jsonb NOT NULL, contract_sha256 text NOT NULL CHECK(length(contract_sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(research_id,contract_sha256)
      );
      CREATE TABLE research_gpu_slots (
        root_id uuid NOT NULL REFERENCES research_execution_roots(id), slot_id text NOT NULL,
        ordinal integer NOT NULL CHECK(ordinal BETWEEN 1 AND 20), binding jsonb NOT NULL,
        binding_sha256 text NOT NULL CHECK(length(binding_sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(root_id,slot_id), UNIQUE(root_id,ordinal)
      );
      CREATE TABLE research_provider_requests (
        request_id text PRIMARY KEY, root_id uuid NOT NULL REFERENCES research_execution_roots(id),
        approval_id text NOT NULL REFERENCES provider_budget_scopes(approval_id),
        purpose text NOT NULL CHECK(purpose IN ('SYNCRAFT_GENERATION','PLANNER_DECISION')),
        ordinal integer NOT NULL CHECK(ordinal BETWEEN 1 AND 32),
        request_sha256 text NOT NULL CHECK(length(request_sha256)=64),
        config_sha256 text NOT NULL CHECK(length(config_sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(root_id,purpose,ordinal),
        CHECK(purpose!='SYNCRAFT_GENERATION' OR ordinal<=6)
      );
      CREATE TABLE optimization_objective_assessments (
        id uuid PRIMARY KEY, objective_id uuid NOT NULL REFERENCES optimization_objectives(id),
        request jsonb NOT NULL, request_sha256 text NOT NULL CHECK(length(request_sha256)=64),
        report jsonb NOT NULL, report_sha256 text NOT NULL CHECK(length(report_sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(objective_id,request_sha256)
      );
      CREATE TABLE research_gpu_children (
        root_id uuid NOT NULL REFERENCES research_execution_roots(id), slot_id text NOT NULL,
        task_id uuid NOT NULL UNIQUE REFERENCES tasks(id), approval_id uuid NOT NULL UNIQUE REFERENCES approvals(id),
        binding jsonb NOT NULL, binding_sha256 text NOT NULL CHECK(length(binding_sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(root_id,slot_id)
      );
      CREATE TRIGGER immutable_optimization_objective BEFORE UPDATE OR DELETE ON optimization_objectives
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_research_execution_root BEFORE UPDATE OR DELETE ON research_execution_roots
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_research_gpu_slot BEFORE UPDATE OR DELETE ON research_gpu_slots
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_research_provider_request BEFORE UPDATE OR DELETE ON research_provider_requests
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_objective_assessment BEFORE UPDATE OR DELETE ON optimization_objective_assessments
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_research_gpu_child BEFORE UPDATE OR DELETE ON research_gpu_children
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
    ''')


def downgrade():
    raise RuntimeError('Preserve immutable research contracts and provider receipts; restore paired backup')
