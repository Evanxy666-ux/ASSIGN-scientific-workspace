"""Permit separately authorized executions without rewriting historical rows."""
from alembic import op

revision = '0012_independent_cloud_execution'
down_revision = '0011_instance_time_budget'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''
        ALTER TABLE assign_cloud_jobs DROP CONSTRAINT IF EXISTS assign_cloud_jobs_scientific_key_key;
        CREATE INDEX IF NOT EXISTS assign_cloud_jobs_scientific_idx ON assign_cloud_jobs(scientific_key);
    ''')


def downgrade():
    raise RuntimeError('Independent execution records cannot be collapsed into one scientific job')
