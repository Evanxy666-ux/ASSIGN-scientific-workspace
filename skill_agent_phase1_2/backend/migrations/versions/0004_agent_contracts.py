"""Independent planner intent/checkpoint tables in the same PostgreSQL platform."""
from pathlib import Path
from alembic import op
revision='0004_agent_contracts'
down_revision='0003_public_literature'
branch_labels=None
depends_on=None

def upgrade():
    source=Path(__file__).resolve().parents[3]/'agent/schema.sql'
    op.get_bind().exec_driver_sql(source.read_text(encoding='utf8'))

def downgrade():raise RuntimeError('RESTORE_VERSION_MATCHED_BACKUP_IN_NEW_DATABASE')
