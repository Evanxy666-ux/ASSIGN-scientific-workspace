"""Server-owned Agent call bindings over the same immutable Artifact Registry."""
from alembic import op
revision='0007_agent_artifacts'
down_revision='0006_cloud_ledger'
branch_labels=None
depends_on=None

def upgrade():
    op.get_bind().exec_driver_sql('''CREATE TABLE assign_agent_artifact_bindings (
      id uuid PRIMARY KEY, artifact_id uuid NOT NULL REFERENCES artifacts(id), research_id uuid NOT NULL REFERENCES researches(id),
      call_id text NOT NULL, request_sha256 text NOT NULL, producer_id text NOT NULL, mode text NOT NULL,
      artifact_type text NOT NULL, execution_status text NOT NULL, node_id text, node_spec_sha256 text,
      UNIQUE(artifact_id,call_id,artifact_type))''')

def downgrade():raise RuntimeError('RESTORE_VERSION_MATCHED_BACKUP_IN_NEW_DATABASE')
