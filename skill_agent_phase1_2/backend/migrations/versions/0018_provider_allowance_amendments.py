"""Append-only second-call allowance; migration does not grant an allowance."""
from alembic import op

revision = '0018_provider_allowances'
down_revision = '0017_handoff_continuation'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''
      CREATE TABLE provider_allowance_amendments (
        amendment_key text PRIMARY KEY,
        pool_id uuid NOT NULL REFERENCES provider_budget_pools(id),
        version integer NOT NULL CHECK(version=2),
        purpose text NOT NULL CHECK(purpose='SYNCRAFT_GENERATION'),
        cumulative_max_calls integer NOT NULL CHECK(cumulative_max_calls=2),
        authority_sha256 text NOT NULL CHECK(length(authority_sha256)=64),
        previous_allowance_sha256 text NOT NULL CHECK(length(previous_allowance_sha256)=64),
        amendment_sha256 text NOT NULL CHECK(length(amendment_sha256)=64),
        approval_id text NOT NULL REFERENCES provider_budget_scopes(approval_id),
        request_sha256 text NOT NULL CHECK(length(request_sha256)=64),
        config_sha256 text NOT NULL CHECK(length(config_sha256)=64),
        payload jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE(pool_id,purpose,version)
      );
      CREATE FUNCTION provider_allowance_protect() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN RAISE EXCEPTION 'PROVIDER_ALLOWANCE_AMENDMENT_IMMUTABLE'; END $$;
      CREATE TRIGGER provider_allowance_protection BEFORE UPDATE OR DELETE ON provider_allowance_amendments
        FOR EACH ROW EXECUTE FUNCTION provider_allowance_protect();
    ''')


def downgrade():
    raise RuntimeError('Restore paired backup; never erase allowance accounting')
