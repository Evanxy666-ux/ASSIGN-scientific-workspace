"""Separate queued generation proposals from scientific evidence."""
from pathlib import Path
from alembic import op

revision = '0010_syncraft_proposal'
down_revision = '0009_scientific_views'
branch_labels = None
depends_on = None


def upgrade():
    source = Path(__file__).resolve().parents[1] / '0010_syncraft_proposal.sql'
    op.get_bind().exec_driver_sql(source.read_text(encoding='utf8'))


def downgrade():
    raise RuntimeError('RESTORE_VERSION_MATCHED_BACKUP_IN_NEW_DATABASE')
