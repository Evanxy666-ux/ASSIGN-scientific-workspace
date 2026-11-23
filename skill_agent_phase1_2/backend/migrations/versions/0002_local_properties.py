"""Local identity registry and independently labelled CPU property evidence."""
from alembic import op
revision='0002_local_properties'
down_revision='0001_platform'
branch_labels=None
depends_on=None


def upgrade():
    for statement in [
        "ALTER TABLE runs DROP CONSTRAINT runs_recipe_check",
        "ALTER TABLE runs ADD CHECK(recipe IN ('REPLAY_A','LOCAL_PROFILE'))",
        "ALTER TABLE runs DROP CONSTRAINT runs_evidence_scope_check",
        "ALTER TABLE runs ADD CHECK(evidence_scope IN ('HISTORICAL_REPLAY','NEW_LOCAL_CPU'))",
        "ALTER TABLE evidence DROP CONSTRAINT evidence_eligibility_check",
        "ALTER TABLE evidence ADD CHECK(eligibility IN ('HISTORICAL_REPLAY','PREDICTIVE_PROPERTIES_ONLY','HOLD'))",
        "CREATE TABLE chemical_entities(identity_hash text PRIMARY KEY, full_inchikey text NOT NULL, identity jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now())",
        "CREATE TABLE source_chemical_bindings(source_record_id uuid PRIMARY KEY REFERENCES source_records(id), identity_hash text REFERENCES chemical_entities(identity_hash), status text NOT NULL, detail jsonb NOT NULL)",
        "INSERT INTO target_policies(id,version,target_accession,status,policy) VALUES ('local-properties-v1','1.0','ANY','LOCAL_PROPERTIES_ONLY','{\"affinity_prediction\":false,\"admet_model\":\"ADMET-AI 2.0.1\",\"applicability\":\"NOT_ESTABLISHED\"}')",
    ]:op.get_bind().exec_driver_sql(statement)


def downgrade():raise RuntimeError('RESTORE_VERSION_MATCHED_BACKUP_IN_NEW_DATABASE')
