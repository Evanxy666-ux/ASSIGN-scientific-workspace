"""Local contact rechecks and registered target panels, no GPU jobs."""
from alembic import op
revision='0005_contacts_panels'
down_revision='0004_agent_contracts'
branch_labels=None
depends_on=None

def upgrade():
    for sql in [
        "ALTER TABLE runs DROP CONSTRAINT runs_recipe_check",
        "ALTER TABLE runs ADD CHECK(recipe IN ('REPLAY_A','LOCAL_PROFILE','LITERATURE_SEARCH','CONTACT_RECHECK'))",
        "ALTER TABLE runs DROP CONSTRAINT runs_evidence_scope_check",
        "ALTER TABLE runs ADD CHECK(evidence_scope IN ('HISTORICAL_REPLAY','NEW_LOCAL_CPU','PUBLIC_LITERATURE','NEW_CONTACTS_HISTORICAL_POSE'))",
        "ALTER TABLE evidence DROP CONSTRAINT evidence_eligibility_check",
        "ALTER TABLE evidence ADD CHECK(eligibility IN ('HISTORICAL_REPLAY','PREDICTIVE_PROPERTIES_ONLY','HOLD','CONTACTS_HISTORICAL_POSE'))",
        "CREATE TABLE target_panels(id text PRIMARY KEY,research_id uuid NOT NULL REFERENCES researches(id),payload jsonb NOT NULL,created_at timestamptz NOT NULL DEFAULT now())",
        "CREATE TABLE derivative_records(id text PRIMARY KEY,research_id uuid NOT NULL REFERENCES researches(id),payload jsonb NOT NULL,created_at timestamptz NOT NULL DEFAULT now())",

    ]:op.get_bind().exec_driver_sql(sql)

def downgrade():raise RuntimeError('RESTORE_VERSION_MATCHED_BACKUP_IN_NEW_DATABASE')
