"""Append-only source authorities; old snapshots and runs stay unchanged."""
from alembic import op

revision = '0016_source_authority'
down_revision = '0015_provider_shared_budget'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''
      CREATE TABLE source_authority_versions (
        version_id text PRIMARY KEY, authority_sha256 text NOT NULL UNIQUE CHECK(length(authority_sha256)=64),
        predecessor_version_id text REFERENCES source_authority_versions(version_id),
        status text NOT NULL CHECK(status='APPROVED'), payload jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
      );
      CREATE TRIGGER immutable_source_authority BEFORE UPDATE OR DELETE ON source_authority_versions
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE TABLE snapshot_source_authorities (
        research_id uuid NOT NULL REFERENCES researches(id), snapshot_id text NOT NULL,
        version_id text NOT NULL REFERENCES source_authority_versions(version_id),
        authority_sha256 text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(research_id,snapshot_id),
        FOREIGN KEY(research_id,snapshot_id) REFERENCES scientific_snapshots(research_id,snapshot_id)
      );
      CREATE TRIGGER immutable_snapshot_source_authority BEFORE UPDATE OR DELETE ON snapshot_source_authorities
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
    ''')


def downgrade():
    raise RuntimeError('PRESERVE_SOURCE_AUTHORITY_HISTORY')
