"""Increment the existing PostgreSQL queue to controlled scientific DAGs."""
from pathlib import Path
from alembic import op

revision = '0008_scientific_dag'
down_revision = '0007_agent_artifacts'
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().exec_driver_sql((Path(__file__).resolve().parents[1] / '0008_scientific_dag.sql').read_text(encoding='utf8'))


def downgrade():
    raise RuntimeError('RESTORE_VERSION_MATCHED_BACKUP_IN_NEW_DATABASE')
