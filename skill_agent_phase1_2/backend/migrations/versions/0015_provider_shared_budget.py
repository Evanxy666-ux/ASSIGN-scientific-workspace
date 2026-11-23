"""One shared USD authorization, durable intents, no production activation."""
from alembic import op

revision = '0015_provider_shared_budget'
down_revision = '0014_research_workflows'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''
      CREATE TABLE provider_budget_pools (
        id uuid PRIMARY KEY, authorization_key text NOT NULL UNIQUE,
        authority_sha256 text NOT NULL CHECK(length(authority_sha256)=64),
        provider_id text NOT NULL, model_id text NOT NULL,
        currency text NOT NULL CHECK(currency='USD'),
        limit_usd numeric(20,10) NOT NULL CHECK(limit_usd>0 AND limit_usd<=10),
        prior_spend_usd numeric(20,10) NOT NULL DEFAULT 0 CHECK(prior_spend_usd>=0),
        status text NOT NULL CHECK(status IN ('HOLD_RECONCILIATION','READY','REVOKED')),
        conditions jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
      );
      CREATE TABLE provider_budget_scopes (
        approval_id text PRIMARY KEY, pool_id uuid NOT NULL REFERENCES provider_budget_pools(id),
        research_id uuid NOT NULL REFERENCES researches(id), purpose text NOT NULL
          CHECK(purpose IN ('SYNCRAFT_GENERATION','PLANNER_DECISION')),
        config_sha256 text NOT NULL CHECK(length(config_sha256)=64),
        authorization_sha256 text NOT NULL CHECK(length(authorization_sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now()
      );
      CREATE TABLE provider_budget_calls (
        request_id text PRIMARY KEY, pool_id uuid NOT NULL REFERENCES provider_budget_pools(id),
        approval_id text NOT NULL REFERENCES provider_budget_scopes(approval_id),
        research_id uuid NOT NULL REFERENCES researches(id), purpose text NOT NULL,
        request_sha256 text NOT NULL CHECK(length(request_sha256)=64),
        config_sha256 text NOT NULL CHECK(length(config_sha256)=64),
        reserved_usd numeric(20,10) NOT NULL CHECK(reserved_usd>0),
        reserved_tokens bigint NOT NULL CHECK(reserved_tokens>0),
        status text NOT NULL CHECK(status IN ('INTENT','UNKNOWN','CONFIRMED')),
        actual_usd numeric(20,10), actual_tokens bigint, receipt jsonb,
        created_at timestamptz NOT NULL DEFAULT now(), settled_at timestamptz,
        CHECK((status='CONFIRMED' AND receipt IS NOT NULL AND actual_usd>=0
          AND actual_usd<=reserved_usd AND actual_tokens>=0 AND actual_tokens<=reserved_tokens)
          OR (status IN ('INTENT','UNKNOWN') AND actual_usd IS NULL AND actual_tokens IS NULL AND receipt IS NULL))
      );
      CREATE FUNCTION provider_budget_protect() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF TG_OP='DELETE' THEN RAISE EXCEPTION 'PROVIDER_LEDGER_IMMUTABLE'; END IF;
        IF TG_TABLE_NAME='provider_budget_scopes' THEN RAISE EXCEPTION 'PROVIDER_SCOPE_IMMUTABLE'; END IF;
        IF TG_TABLE_NAME='provider_budget_pools' THEN
          IF (to_jsonb(NEW)-'status'-'conditions'-'prior_spend_usd') IS DISTINCT FROM
             (to_jsonb(OLD)-'status'-'conditions'-'prior_spend_usd')
             OR NEW.prior_spend_usd<OLD.prior_spend_usd THEN
            RAISE EXCEPTION 'PROVIDER_AUTHORITY_IMMUTABLE';
          END IF;
        ELSE
          IF OLD.status='CONFIRMED' OR
             (to_jsonb(NEW)-'status'-'actual_usd'-'actual_tokens'-'receipt'-'settled_at') IS DISTINCT FROM
             (to_jsonb(OLD)-'status'-'actual_usd'-'actual_tokens'-'receipt'-'settled_at')
             OR (OLD.status='UNKNOWN' AND NEW.status='INTENT') THEN
             RAISE EXCEPTION 'PROVIDER_CALL_IMMUTABLE_OR_REPLAY';
          END IF;
        END IF;
        RETURN NEW;
      END $$;
      CREATE TRIGGER provider_pool_protection BEFORE UPDATE OR DELETE ON provider_budget_pools
        FOR EACH ROW EXECUTE FUNCTION provider_budget_protect();
      CREATE TRIGGER provider_scope_protection BEFORE UPDATE OR DELETE ON provider_budget_scopes
        FOR EACH ROW EXECUTE FUNCTION provider_budget_protect();
      CREATE TRIGGER provider_call_protection BEFORE UPDATE OR DELETE ON provider_budget_calls
        FOR EACH ROW EXECUTE FUNCTION provider_budget_protect();
    ''')


def downgrade():
    raise RuntimeError('Restore paired database/code backup; do not erase provider accounting')
