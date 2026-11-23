"""Display metadata and audit receipts for the existing scientific research registry."""
from alembic import op

revision = '0034_research_management'
down_revision = '0033_prospective_input'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE research_metadata (
            research_id uuid PRIMARY KEY REFERENCES researches(id),
            display_name text NOT NULL, species text NOT NULL DEFAULT '',
            target_name text NOT NULL DEFAULT '', objective text NOT NULL DEFAULT '',
            description text NOT NULL DEFAULT '', archived boolean NOT NULL DEFAULT false,
            revision integer NOT NULL CHECK (revision >= 1),
            updated_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE research_management_events (
            id bigserial PRIMARY KEY, research_id uuid NOT NULL REFERENCES researches(id),
            kind text NOT NULL, revision integer NOT NULL, fields text[] NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX management_events_research ON research_management_events(research_id, id DESC);
        CREATE TRIGGER immutable_research_management_event BEFORE UPDATE OR DELETE ON research_management_events
            FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
        CREATE INDEX researches_accession_lookup ON researches(upper(target_accession));
        CREATE TABLE study_stage_reports (
            research_id uuid NOT NULL REFERENCES researches(id), snapshot_id text NOT NULL,
            payload jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY(research_id,snapshot_id)
        );
        CREATE TRIGGER immutable_study_stage_report BEFORE UPDATE OR DELETE ON study_stage_reports
            FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
    """)


def downgrade():
    raise RuntimeError('Preserve research provenance. Roll back the compatible application.')
