"""Public literature jobs; no arbitrary URLs or private query payloads."""
from alembic import op
revision='0003_public_literature'
down_revision='0002_local_properties'
branch_labels=None
depends_on=None

def upgrade():
    for statement in [
        "ALTER TABLE runs DROP CONSTRAINT runs_recipe_check",
        "ALTER TABLE runs ADD CHECK(recipe IN ('REPLAY_A','LOCAL_PROFILE','LITERATURE_SEARCH'))",
        "ALTER TABLE runs DROP CONSTRAINT runs_evidence_scope_check",
        "ALTER TABLE runs ADD CHECK(evidence_scope IN ('HISTORICAL_REPLAY','NEW_LOCAL_CPU','PUBLIC_LITERATURE'))",
        "ALTER TABLE runs ADD COLUMN parameters jsonb NOT NULL DEFAULT '{}'",
        "CREATE TABLE literature_results(run_id uuid PRIMARY KEY REFERENCES runs(id), payload jsonb NOT NULL, sha256 text NOT NULL)",

    ]:op.get_bind().exec_driver_sql(statement)

def downgrade():raise RuntimeError('RESTORE_VERSION_MATCHED_BACKUP_IN_NEW_DATABASE')
