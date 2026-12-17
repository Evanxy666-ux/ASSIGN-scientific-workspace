-- Dedicated candidate audit database. Scientific records and historical checkpoints stay in their source DB.
CREATE TABLE IF NOT EXISTS m23_agent_run (
    id uuid PRIMARY KEY, research_id uuid NOT NULL, view_name text NOT NULL,
    campaign text NOT NULL, grant_sha text NOT NULL, state jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE(campaign,view_name,research_id)
);
CREATE TABLE IF NOT EXISTS m23_agent_command (
    run_id uuid NOT NULL REFERENCES m23_agent_run, action text NOT NULL,
    key text NOT NULL, content_sha text NOT NULL, PRIMARY KEY(run_id,action,key)
);
CREATE TABLE IF NOT EXISTS m23_agent_event (
    run_id uuid NOT NULL REFERENCES m23_agent_run, revision integer NOT NULL, action text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(), record jsonb NOT NULL,
    PRIMARY KEY(run_id,revision)
);
CREATE TABLE IF NOT EXISTS m23_agent_invocation (
    id uuid PRIMARY KEY, campaign text NOT NULL, run_id uuid NOT NULL REFERENCES m23_agent_run,
    ordinal integer NOT NULL, state text NOT NULL, prompt_sha text NOT NULL,
    reserve_tokens integer NOT NULL, reserve_micro_cny integer NOT NULL,
    accounting jsonb, response_sha text, started_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(run_id,ordinal)
);
