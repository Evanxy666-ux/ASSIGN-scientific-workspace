"""Persist the reviewed QC publication enum repair without changing evidence."""
from alembic import op

revision = '0013_scientific_eligibility'
down_revision = '0012_independent_cloud_execution'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE evidence DROP CONSTRAINT IF EXISTS evidence_eligibility_check;
        ALTER TABLE evidence ADD CONSTRAINT evidence_eligibility_check CHECK (eligibility IN
          ('HISTORICAL_REPLAY','PREDICTIVE_PROPERTIES_ONLY','HOLD','CONTACTS_HISTORICAL_POSE','ELIGIBLE','CONTACT_MAPPING_ELIGIBLE'));
    """)


def downgrade():
    raise RuntimeError('Qualified scientific evidence must not be rewritten to historical eligibility')
