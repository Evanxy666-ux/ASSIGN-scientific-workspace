-- Add M3 records without changing the base Alembic revision.
CREATE TABLE m3_cloud_server_profile (
    id uuid PRIMARY KEY,
    name text NOT NULL UNIQUE,
    host text NOT NULL,
    port integer NOT NULL CHECK (port BETWEEN 1 AND 65535),
    username text NOT NULL,
    auth_kind text NOT NULL CHECK (auth_kind IN ('PASSWORD', 'PRIVATE_KEY')),
    secret_ref text NOT NULL,
    remote_work_dir text NOT NULL,
    remote_python_hint text NOT NULL,
    remote_d2_overlay_dir text,
    host_key_fingerprint text,
    profile_revision integer NOT NULL DEFAULT 1,
    is_default boolean NOT NULL DEFAULT false,
    last_probe_json jsonb,
    last_probed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX idx_m3_default_profile ON m3_cloud_server_profile (is_default) WHERE is_default;

CREATE TABLE m3_cloud_boltz_plan (
    id uuid PRIMARY KEY,
    study_id uuid NOT NULL REFERENCES researches(id) ON DELETE CASCADE,
    assistant_run_id uuid REFERENCES assistant_run(id) ON DELETE SET NULL,
    server_profile_id uuid NOT NULL REFERENCES m3_cloud_server_profile(id) ON DELETE RESTRICT,
    protocol text NOT NULL CHECK (protocol IN ('STANDARD', 'D2')),
    guidance_mode text NOT NULL DEFAULT 'UNCONSTRAINED',
    construct_id uuid,
    construct_window_json jsonb NOT NULL,
    molecule_ids_json jsonb NOT NULL,
    seeds_json jsonb NOT NULL,
    msa_mode text NOT NULL CHECK (msa_mode IN ('FROZEN_REUSE', 'STAGE0_FREEZE_EXTERNAL', 'STAGE0_FREEZE_LOCAL_MMSEQS', 'USER_UPLOADED', 'SINGLE_SEQUENCE')),
    frozen_msa_sha256 text,
    external_msa_disclosed boolean NOT NULL,
    max_job_runtime_sec integer NOT NULL CHECK (max_job_runtime_sec BETWEEN 60 AND 14400),
    max_plan_runtime_sec integer NOT NULL CHECK (max_plan_runtime_sec BETWEEN 60 AND 43200 AND max_plan_runtime_sec >= max_job_runtime_sec),
    approved_scope_json jsonb NOT NULL,
    post_analysis_json jsonb NOT NULL DEFAULT '{"heavy_atom_distance":true,"plip":true}'::jsonb,
    status text NOT NULL CHECK (status IN ('PROPOSED','APPROVED','MSA_FREEZING','RUNNING','COMPLETED','PARTIAL','FAILED','CANCELLED')),
    plan_sha256 text NOT NULL,
    approved_at timestamptz,
    cancel_requested_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_m3_plan_study ON m3_cloud_boltz_plan (study_id, created_at DESC);

CREATE TABLE m3_cloud_boltz_job (
    id uuid PRIMARY KEY,
    plan_id uuid NOT NULL REFERENCES m3_cloud_boltz_plan(id) ON DELETE CASCADE,
    study_id uuid NOT NULL REFERENCES researches(id) ON DELETE CASCADE,
    server_profile_id uuid NOT NULL REFERENCES m3_cloud_server_profile(id) ON DELETE RESTRICT,
    job_kind text NOT NULL CHECK (job_kind IN ('MSA_FREEZE','PREDICTION')),
    molecule_id text NOT NULL,
    seed integer NOT NULL,
    attempt_id uuid NOT NULL UNIQUE,
    idempotency_token text NOT NULL UNIQUE,
    package_id uuid,
    package_sha256 text,
    remote_job_dir text NOT NULL,
    remote_pid integer,
    remote_boot_id text,
    status text NOT NULL CHECK (status IN ('QUEUED','UPLOADING','SUBMITTING_IN_FLIGHT','SUBMITTED','RUNNING','COLLECTING','COMMITTING','ANALYZING','COMPLETED','FAILED','CANCELLED','RECONCILE')),
    imported_prediction_run_id uuid,
    analysis_job_id uuid,
    result_bundle_sha256 text,
    error_code text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (plan_id, job_kind, molecule_id, seed)
);
CREATE INDEX idx_m3_job_plan ON m3_cloud_boltz_job (plan_id, created_at);
CREATE INDEX idx_m3_job_active ON m3_cloud_boltz_job (server_profile_id, status);
GRANT SELECT, INSERT, UPDATE ON m3_cloud_server_profile, m3_cloud_boltz_plan, m3_cloud_boltz_job TO assign_unified_app;
GRANT DELETE ON m3_cloud_server_profile TO assign_unified_app;
