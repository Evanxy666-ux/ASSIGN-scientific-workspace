"""Append-only, independently qualified 3D query files; legacy handoffs retained."""
from alembic import op

revision = '0022_structure_exports'
down_revision = '0021_syncraft_batches'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''
      ALTER TABLE runs DROP CONSTRAINT runs_recipe_check;
      ALTER TABLE runs ADD CHECK(recipe IN ('REPLAY_A','LOCAL_PROFILE','LITERATURE_SEARCH','CONTACT_RECHECK',
        'SCIENCE_EVALUATION_V1','SYNCRAFT_PROPOSAL','HANDOFF_LOCAL_PREFLIGHT','PUBLIC_TARGET_ANNOTATION_V1',
        'SYNCRAFT_BATCH','SYNCRAFT_CATALOG','STRUCTURE_EXPORT'));
      CREATE TABLE structure_exports (
        id uuid PRIMARY KEY, research_id uuid NOT NULL REFERENCES researches(id),
        molecule_id uuid NOT NULL REFERENCES molecules(id), run_id uuid NOT NULL REFERENCES runs(id),
        request_sha256 text NOT NULL CHECK(length(request_sha256)=64),
        status text NOT NULL CHECK(status IN ('READY_FOR_MANUAL_UPLOAD','HOLD')),
        manifest jsonb NOT NULL, manifest_sha256 text NOT NULL CHECK(length(manifest_sha256)=64),
        artifact_id uuid REFERENCES artifacts(id), manifest_artifact_id uuid NOT NULL REFERENCES artifacts(id),
        depiction_artifact_id uuid REFERENCES artifacts(id), hold_reasons jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(research_id,request_sha256)
      );
      CREATE FUNCTION protect_structure_export() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN RAISE EXCEPTION 'STRUCTURE_EXPORT_IMMUTABLE'; END $$;
      CREATE TRIGGER structure_export_immutable BEFORE UPDATE OR DELETE ON structure_exports
        FOR EACH ROW EXECUTE FUNCTION protect_structure_export();
    ''')


def downgrade():
    raise RuntimeError('Use paired backup; do not delete scientific query files')
