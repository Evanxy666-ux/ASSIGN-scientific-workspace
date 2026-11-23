-- Apply through the platform migration transaction. No separate database.
CREATE TABLE IF NOT EXISTS assign_agent_checkpoints (
    research_id text PRIMARY KEY,
    revision bigint NOT NULL CHECK (revision >= 0),
    state text NOT NULL,
    snapshot jsonb NOT NULL,
    snapshot_sha256 text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS assign_agent_calls (
    research_id text NOT NULL REFERENCES assign_agent_checkpoints(research_id),
    call_id text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('MODEL', 'TOOL')),
    status text NOT NULL,
    request_sha256 text NOT NULL,
    record jsonb NOT NULL,
    PRIMARY KEY(research_id, call_id)
);
CREATE TABLE IF NOT EXISTS assign_agent_events (
    research_id text NOT NULL REFERENCES assign_agent_checkpoints(research_id),
    revision bigint NOT NULL,
    event text NOT NULL,
    detail jsonb NOT NULL,
    previous_hash text,
    event_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(research_id, revision)
);
CREATE TABLE IF NOT EXISTS assign_syncraft_calls (
    request_id text PRIMARY KEY,
    request_sha256 text NOT NULL,
    reservation_id text NOT NULL,
    status text NOT NULL,
    result jsonb,
    updated_at timestamptz NOT NULL DEFAULT now()
);
