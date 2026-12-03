CREATE TABLE target_policies (
 id text PRIMARY KEY, version text NOT NULL, target_accession text NOT NULL,
 status text NOT NULL, policy jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE researches (
 id uuid PRIMARY KEY, name text NOT NULL, target_accession text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE input_batches (
 id uuid PRIMARY KEY, research_id uuid REFERENCES researches(id), kind text NOT NULL,
 status text NOT NULL, content_sha256 text NOT NULL, metadata jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE source_records (
 id uuid PRIMARY KEY, batch_id uuid NOT NULL REFERENCES input_batches(id), ordinal integer NOT NULL,
 raw_record jsonb NOT NULL, UNIQUE(batch_id,ordinal)
);
CREATE TABLE molecules (
 id uuid PRIMARY KEY, batch_id uuid REFERENCES input_batches(id), source_record_id uuid REFERENCES source_records(id),
 external_id text NOT NULL, role text NOT NULL CHECK(role IN ('CANDIDATE','REFERENCE')),
 smiles text, identity_status text NOT NULL, identity jsonb NOT NULL DEFAULT '{}'
);
CREATE TABLE reference_bindings (
 id uuid PRIMARY KEY, molecule_id uuid NOT NULL REFERENCES molecules(id), target_policy_id text NOT NULL REFERENCES target_policies(id),
 provenance jsonb NOT NULL
);
CREATE TABLE selection_sets (
 id uuid PRIMARY KEY, batch_id uuid NOT NULL REFERENCES input_batches(id), policy jsonb NOT NULL,
 selected_ids jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE runs (
 id uuid PRIMARY KEY, research_id uuid NOT NULL REFERENCES researches(id),
 input_batch_id uuid REFERENCES input_batches(id), target_policy_id text NOT NULL REFERENCES target_policies(id),
 recipe text NOT NULL CHECK(recipe='REPLAY_A'), evidence_scope text NOT NULL CHECK(evidence_scope='HISTORICAL_REPLAY'),
 status text NOT NULL, desired_state text NOT NULL DEFAULT 'RUNNING', execution_id uuid NOT NULL,
 current_node text, error_code text, source_manifest_sha256 text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE tasks (
 id uuid PRIMARY KEY, run_id uuid NOT NULL UNIQUE REFERENCES runs(id), kind text NOT NULL,
 status text NOT NULL, fence bigint NOT NULL DEFAULT 0, attempt_count integer NOT NULL DEFAULT 0,
 worker_id uuid, lease_until timestamptz, heartbeat_at timestamptz, execution_id uuid NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX tasks_ready ON tasks(created_at) WHERE status='QUEUED';
CREATE TABLE task_attempts (
 id uuid PRIMARY KEY, task_id uuid NOT NULL REFERENCES tasks(id), ordinal integer NOT NULL,
 fence bigint NOT NULL, execution_id uuid NOT NULL, worker_id uuid NOT NULL, status text NOT NULL,
 started_at timestamptz NOT NULL DEFAULT now(), ended_at timestamptz, error_code text,
 UNIQUE(task_id,ordinal)
);
CREATE TABLE workers (
 id uuid PRIMARY KEY, kind text NOT NULL, status text NOT NULL, capabilities jsonb NOT NULL,
 heartbeat_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE external_jobs (
 id uuid PRIMARY KEY, task_id uuid NOT NULL REFERENCES tasks(id), provider text NOT NULL,
 request_hash text NOT NULL, status text NOT NULL, remote_id text,
 UNIQUE(provider,request_hash)
);
CREATE TABLE artifacts (
 id uuid PRIMARY KEY, run_id uuid NOT NULL REFERENCES runs(id), execution_id uuid NOT NULL,
 relative_path text NOT NULL, sha256 text NOT NULL, size_bytes bigint NOT NULL, media_type text NOT NULL,
 kind text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(run_id,execution_id,relative_path)
);
CREATE TABLE evidence (
 id uuid PRIMARY KEY, run_id uuid NOT NULL REFERENCES runs(id), execution_id uuid NOT NULL,
 molecule_external_id text NOT NULL, role text NOT NULL, payload jsonb NOT NULL,
 eligibility text NOT NULL CHECK(eligibility='HISTORICAL_REPLAY'), UNIQUE(run_id,execution_id,molecule_external_id)
);
CREATE TABLE approvals (
 id uuid PRIMARY KEY, run_id uuid REFERENCES runs(id), kind text NOT NULL,
 status text NOT NULL, scope jsonb NOT NULL, decision jsonb, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE budget_reservations (
 id uuid PRIMARY KEY, run_id uuid NOT NULL REFERENCES runs(id), resource text NOT NULL,
 amount numeric NOT NULL CHECK(amount>=0), status text NOT NULL
);
CREATE TABLE events (
 id bigserial PRIMARY KEY, run_id uuid NOT NULL REFERENCES runs(id), kind text NOT NULL,
 actor text NOT NULL DEFAULT 'SERVICE_DETERMINISTIC', payload jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX events_run_cursor ON events(run_id,id);
CREATE TABLE nominations (
 id uuid PRIMARY KEY, run_id uuid NOT NULL REFERENCES runs(id), molecule_external_id text NOT NULL,
 status text NOT NULL, rationale jsonb NOT NULL
);
CREATE TABLE idempotency_keys (
 key text NOT NULL, endpoint text NOT NULL, body_sha256 text NOT NULL,
 response jsonb NOT NULL, status_code integer NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(key,endpoint)
);
