"""Inert root compilation provenance; no execution or expense ledger changes."""
from alembic import op

revision = '0024_research_compiler'
down_revision = '0023_research_execution'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''
      CREATE TABLE research_compiler_source_reads (
        root_id uuid PRIMARY KEY REFERENCES research_execution_roots(id),
        artifact_id uuid NOT NULL UNIQUE REFERENCES artifacts(id),
        binding jsonb NOT NULL, binding_sha256 text NOT NULL CHECK(length(binding_sha256)=64)
      );
      CREATE TABLE research_compiler_sources (
        root_id uuid NOT NULL REFERENCES research_execution_roots(id), source_key text NOT NULL,
        molecule_id uuid NOT NULL REFERENCES molecules(id), binding jsonb NOT NULL,
        binding_sha256 text NOT NULL CHECK(length(binding_sha256)=64),
        PRIMARY KEY(root_id,source_key)
      );
      CREATE TABLE research_compiler_branches (
        root_id uuid NOT NULL REFERENCES research_execution_roots(id), branch_key text NOT NULL,
        run_id uuid NOT NULL UNIQUE REFERENCES runs(id), binding jsonb NOT NULL,
        binding_sha256 text NOT NULL CHECK(length(binding_sha256)=64),
        PRIMARY KEY(root_id,branch_key)
      );
      CREATE TABLE research_compilations (
        id uuid PRIMARY KEY, root_id uuid NOT NULL REFERENCES research_execution_roots(id),
        request jsonb NOT NULL, request_sha256 text NOT NULL CHECK(length(request_sha256)=64),
        manifest jsonb NOT NULL, manifest_sha256 text NOT NULL CHECK(length(manifest_sha256)=64),
        artifact_id uuid NOT NULL REFERENCES artifacts(id), created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE(root_id,request_sha256)
      );
      CREATE TRIGGER immutable_compiler_source_read BEFORE UPDATE OR DELETE ON research_compiler_source_reads
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_compiler_source BEFORE UPDATE OR DELETE ON research_compiler_sources
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_compiler_branch BEFORE UPDATE OR DELETE ON research_compiler_branches
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TRIGGER immutable_research_compilation BEFORE UPDATE OR DELETE ON research_compilations
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
    ''')


def downgrade():
    raise RuntimeError('Preserve compiler source reads, paused Runs and immutable preparation versions')
