-- Apply through the platform's main PostgreSQL migration system.
-- UNKNOWN/cancelled reservations are not automatically refunded.
CREATE TABLE IF NOT EXISTS assign_cloud_grants (
    grant_id text PRIMARY KEY,
    limits_sha256 text NOT NULL,
    max_jobs bigint NOT NULL CHECK (max_jobs > 0),
    max_cost numeric CHECK (max_cost > 0),
    max_seconds numeric NOT NULL CHECK (max_seconds > 0),
    reserved_jobs bigint NOT NULL DEFAULT 0 CHECK (reserved_jobs BETWEEN 0 AND max_jobs),
    reserved_cost numeric DEFAULT 0 CHECK (reserved_cost BETWEEN 0 AND max_cost),
    reserved_seconds numeric NOT NULL DEFAULT 0 CHECK (reserved_seconds BETWEEN 0 AND max_seconds),
    cost_mode text NOT NULL DEFAULT 'COST_CAPPED',
    CONSTRAINT assign_cloud_grants_mode_unique UNIQUE(grant_id,cost_mode),
    CONSTRAINT assign_cloud_grants_cost_mode_check CHECK (
        (cost_mode='COST_CAPPED' AND max_cost IS NOT NULL AND reserved_cost IS NOT NULL) OR
        (cost_mode='INSTANCE_TIME_ACCEPTED_V1' AND max_cost IS NULL AND reserved_cost IS NULL AND max_jobs=1 AND max_seconds=14400))
);
CREATE TABLE IF NOT EXISTS assign_cloud_jobs (
    job_id text PRIMARY KEY,
    scientific_key text NOT NULL,
    spec jsonb NOT NULL,
    spec_sha256 text NOT NULL,
    mode text NOT NULL CHECK (mode IN ('TEST_DOUBLE','REGISTERED_PRODUCTION')),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS assign_cloud_jobs_scientific_idx ON assign_cloud_jobs(scientific_key);
CREATE TABLE IF NOT EXISTS assign_cloud_attempts (
    job_id text NOT NULL REFERENCES assign_cloud_jobs(job_id),
    attempt_id text NOT NULL,
    state text NOT NULL CHECK (state IN ('SUBMIT_INTENT','SUBMITTED','RUNNING','COMPLETED','FAILED','EXTERNAL_JOB_UNKNOWN','CANCEL_REQUESTED','CANCELLED')),
    receipt jsonb,
    queries integer NOT NULL DEFAULT 0 CHECK (queries BETWEEN 0 AND 3),
    grant_id text NOT NULL REFERENCES assign_cloud_grants(grant_id),
    reserved_cost numeric CHECK (reserved_cost >= 0),
    reserved_seconds numeric NOT NULL CHECK (reserved_seconds >= 0),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(job_id,attempt_id),
    cost_mode text NOT NULL DEFAULT 'COST_CAPPED',
    CONSTRAINT assign_cloud_attempts_cost_mode_check CHECK (
        (cost_mode='COST_CAPPED' AND reserved_cost IS NOT NULL) OR
        (cost_mode='INSTANCE_TIME_ACCEPTED_V1' AND reserved_cost IS NULL AND reserved_seconds=14400)),
    CONSTRAINT assign_cloud_attempts_grant_mode_fk FOREIGN KEY(grant_id,cost_mode) REFERENCES assign_cloud_grants(grant_id,cost_mode)
);
CREATE TABLE IF NOT EXISTS assign_cloud_events (
    id bigserial PRIMARY KEY,
    job_id text NOT NULL,
    attempt_id text NOT NULL,
    event text NOT NULL,
    detail jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY(job_id,attempt_id) REFERENCES assign_cloud_attempts(job_id,attempt_id)
);
CREATE INDEX IF NOT EXISTS assign_cloud_events_job_idx ON assign_cloud_events(job_id,id);
