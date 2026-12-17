CREATE TABLE assign_extension_migrations (
    version TEXT PRIMARY KEY,
    script_sha256 TEXT NOT NULL,
    schema_fingerprint TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE assistant_run (
    id UUID PRIMARY KEY,
    study_id UUID NOT NULL REFERENCES researches(id) ON DELETE CASCADE,
    objective TEXT NOT NULL,
    allow_local_action BOOLEAN NOT NULL DEFAULT FALSE,
    side_effects_used INTEGER NOT NULL DEFAULT 0 CHECK (side_effects_used IN (0, 1)),
    status TEXT NOT NULL,                  -- READY | RUNNING | COMPLETE | BLOCKED | RECONCILE | AWAIT_HUMAN | CANCELLED | FAILED
    auth_mode TEXT NOT NULL DEFAULT 'local-byok',
    idempotency_key TEXT,
    dataset_version TEXT NOT NULL DEFAULT '',
    provenance_source TEXT NOT NULL DEFAULT 'LIVE_20872', -- LIVE_20872 | M23_BEFORE | M23_AFTER | M23_B1 | M23_B2_ISOLATED | M23_PROJECT_RECOVERY_ISOLATED | M23_PROJECT_PROGRESS
    provenance_badge TEXT,
    checkpoint INTEGER NOT NULL DEFAULT 0,
    is_archived_m23 BOOLEAN NOT NULL DEFAULT FALSE,
    legacy_kind TEXT,
    legacy_source_id TEXT,
    platform_preload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    model_selected_tools_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    actual_observations_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    final_judgment_json JSONB,
    evidence_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    action_audit_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX uq_assistant_run_active ON assistant_run(study_id)
    WHERE status IN ('READY','RUNNING') AND NOT is_archived_m23;

CREATE UNIQUE INDEX uq_assistant_run_idempotency
    ON assistant_run (study_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE UNIQUE INDEX uq_assistant_run_legacy_source
    ON assistant_run (legacy_kind, legacy_source_id) WHERE legacy_source_id IS NOT NULL;
CREATE INDEX idx_assistant_run_study_updated
    ON assistant_run (study_id, updated_at DESC);

CREATE TABLE cny_provider_ledger (
    ledger_id TEXT PRIMARY KEY,            -- 'deepseek-official-cny-v1'
    currency TEXT NOT NULL CHECK (currency = 'CNY'),
    ceiling_micro_cny BIGINT NOT NULL CHECK (ceiling_micro_cny = 100000000),
    seeded_historical_micro_cny BIGINT NOT NULL CHECK (seeded_historical_micro_cny >= 1841022),
    seeded_unsettled_holds_micro_cny BIGINT NOT NULL CHECK (seeded_unsettled_holds_micro_cny >= 287757),
    seed_evidence_sha256 TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE cny_provider_call (
    id UUID PRIMARY KEY,
    ledger_id TEXT NOT NULL REFERENCES cny_provider_ledger(ledger_id),
    purpose TEXT NOT NULL CHECK (purpose IN ('RESEARCH_ASSISTANT', 'SYNCRAFT_AI_EDIT')),
    study_id UUID REFERENCES researches(id) ON DELETE SET NULL,
    run_or_generation_id UUID NOT NULL,
    step_key TEXT NOT NULL,
    model_id TEXT NOT NULL,
    prompt_sha256 TEXT NOT NULL,
    input_bound_bytes INTEGER CHECK (input_bound_bytes > 0),
    max_output_tokens INTEGER NOT NULL CHECK (max_output_tokens > 0),
    reserved_micro_cny BIGINT NOT NULL CHECK (reserved_micro_cny >= 0),
    charged_micro_cny BIGINT NOT NULL CHECK (charged_micro_cny >= 0),
    input_tokens INTEGER,
    output_tokens INTEGER,
    state TEXT NOT NULL CHECK (state IN ('DISPATCHED','ACCOUNTED','ACCOUNTED_UPPER','UNKNOWN','USAGE_UNKNOWN','LIMIT_EXCEEDED','CANCELLED_BEFORE_SEND')),
    response_sha256 TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    settled_at TIMESTAMPTZ,
    operation_fingerprint TEXT NOT NULL,
    CHECK (input_bound_bytes IS NOT NULL OR state='ACCOUNTED_UPPER'),
    UNIQUE (purpose, run_or_generation_id, step_key)
);

CREATE UNIQUE INDEX uq_cny_pending_operation ON cny_provider_call(operation_fingerprint)
    WHERE state IN ('DISPATCHED','UNKNOWN','USAGE_UNKNOWN','LIMIT_EXCEEDED');

CREATE TABLE cny_unknown_fence (
    invocation_id UUID PRIMARY KEY,
    purpose TEXT NOT NULL,
    run_or_generation_id UUID NOT NULL,
    step_key TEXT NOT NULL,
    prompt_sha256 TEXT NOT NULL,
    operation_fingerprint TEXT NOT NULL,
    reserved_micro_cny BIGINT NOT NULL,
    reason TEXT NOT NULL,
    UNIQUE(purpose,run_or_generation_id,step_key),
    sealed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

GRANT SELECT ON assign_extension_migrations, cny_provider_ledger TO assign_unified_app;
GRANT SELECT, INSERT, UPDATE ON assistant_run, cny_provider_call TO assign_unified_app;
GRANT SELECT, INSERT ON cny_unknown_fence TO assign_unified_app;
