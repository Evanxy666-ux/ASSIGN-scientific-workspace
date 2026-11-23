"""Persistent local replay platform."""
from pathlib import Path
from alembic import op

revision = '0001_platform'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    sql = (Path(__file__).resolve().parents[2] / 'schema.sql').read_text(encoding='utf8')
    for statement in sql.split(';'):
        if statement.strip():
            op.get_bind().exec_driver_sql(statement)


def downgrade():
    raise RuntimeError('DESTRUCTIVE_DOWNGRADE_DISABLED_ARCHIVE_AND_REVIEW_REQUIRED')
