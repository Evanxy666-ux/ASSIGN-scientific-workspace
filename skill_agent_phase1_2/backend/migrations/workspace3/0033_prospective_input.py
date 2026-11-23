"""Allow locally registered prospective scientific input without creating a prediction."""
from alembic import op

revision = '0033_prospective_input'
down_revision = '0032_prospective_screening'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""ALTER TABLE runs DROP CONSTRAINT runs_recipe_check;
        ALTER TABLE runs ADD CONSTRAINT runs_recipe_check CHECK(recipe IN
        ('REPLAY_A','LOCAL_PROFILE','LITERATURE_SEARCH','CONTACT_RECHECK','SCIENCE_EVALUATION_V1',
         'SYNCRAFT_PROPOSAL','HANDOFF_LOCAL_PREFLIGHT','PUBLIC_TARGET_ANNOTATION_V1','SYNCRAFT_BATCH',
         'SYNCRAFT_CATALOG','STRUCTURE_EXPORT','HISTORICAL_EVIDENCE_REVALIDATION','PROSPECTIVE_INPUT'))""")


def downgrade():
    raise RuntimeError('Preserve original evidence and roll back compatible application readers.')
