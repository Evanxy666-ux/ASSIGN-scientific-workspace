"""Permit reviewed single-call allowance chains; never register an allowance."""
from alembic import op

revision='0019_provider_allowance_chain'
down_revision='0018_provider_allowances'
branch_labels=None
depends_on=None


def upgrade():
    op.execute('''
      ALTER TABLE provider_allowance_amendments
        DROP CONSTRAINT provider_allowance_amendments_version_check,
        DROP CONSTRAINT provider_allowance_amendments_cumulative_max_calls_check,
        ADD CONSTRAINT provider_allowance_version_bound CHECK(version>=2),
        ADD CONSTRAINT provider_allowance_cumulative_bound CHECK(cumulative_max_calls=version),
        ADD CONSTRAINT provider_allowance_unique_approval UNIQUE(pool_id,purpose,approval_id),
        ADD CONSTRAINT provider_allowance_unique_request UNIQUE(pool_id,purpose,request_sha256);
      CREATE FUNCTION provider_allowance_chain_insert() RETURNS trigger LANGUAGE plpgsql AS $$
      DECLARE previous provider_allowance_amendments%ROWTYPE;
      BEGIN
        PERFORM id FROM provider_budget_pools WHERE id=NEW.pool_id FOR UPDATE;
        SELECT * INTO previous FROM provider_allowance_amendments
          WHERE pool_id=NEW.pool_id AND purpose=NEW.purpose ORDER BY version DESC LIMIT 1;
        IF FOUND THEN
          IF NEW.version<>previous.version+1 OR NEW.cumulative_max_calls<>previous.cumulative_max_calls+1
            OR NEW.previous_allowance_sha256<>previous.amendment_sha256 THEN
            RAISE EXCEPTION 'PROVIDER_ALLOWANCE_CHAIN_MUST_INCREMENT_ONE';
          END IF;
        ELSIF NEW.version<>2 OR NEW.cumulative_max_calls<>2 THEN
          RAISE EXCEPTION 'PROVIDER_ALLOWANCE_CHAIN_MUST_BEGIN_AT_TWO';
        END IF;
        RETURN NEW;
      END $$;
      CREATE TRIGGER provider_allowance_chain_insertion BEFORE INSERT ON provider_allowance_amendments
        FOR EACH ROW EXECUTE FUNCTION provider_allowance_chain_insert();
    ''')


def downgrade():
    raise RuntimeError('Restore paired backup; never erase allowance accounting')
