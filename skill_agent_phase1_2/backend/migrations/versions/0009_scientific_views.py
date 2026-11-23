"""Immutable scientific snapshots over the existing artifact registry."""
from alembic import op
revision = '0009_scientific_views'
down_revision = '0008_scientific_dag'
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().exec_driver_sql('''CREATE TABLE scientific_snapshots (
      research_id uuid NOT NULL REFERENCES researches(id), snapshot_id text NOT NULL,
      run_id uuid NOT NULL REFERENCES runs(id), artifact_id uuid NOT NULL REFERENCES artifacts(id),
      source_class text NOT NULL, cohort_id text NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(research_id,snapshot_id));
      CREATE TABLE research_overviews (
      research_id uuid PRIMARY KEY REFERENCES researches(id), snapshot_id text NOT NULL,
      FOREIGN KEY(research_id,snapshot_id) REFERENCES scientific_snapshots(research_id,snapshot_id));''')


def downgrade():
    raise RuntimeError('RESTORE_VERSION_MATCHED_BACKUP_IN_NEW_DATABASE')
