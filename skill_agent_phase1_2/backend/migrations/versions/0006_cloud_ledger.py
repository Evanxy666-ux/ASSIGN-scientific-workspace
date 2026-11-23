"""Cloud intents and budgets share the platform PostgreSQL backup boundary."""
from pathlib import Path
from alembic import op
revision='0006_cloud_ledger'
down_revision='0005_contacts_panels'
branch_labels=None
depends_on=None

def upgrade():op.get_bind().exec_driver_sql((Path(__file__).resolve().parents[3]/'scientific/remote_job_schema.sql').read_text(encoding='utf8'))
def downgrade():raise RuntimeError('RESTORE_VERSION_MATCHED_BACKUP_IN_NEW_DATABASE')
