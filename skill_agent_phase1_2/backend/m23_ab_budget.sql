-- Isolated Agent audit database only. The scientific databases do not own these tables.
CREATE TABLE IF NOT EXISTS m23_ab_case (
    run_id uuid PRIMARY KEY, campaign text NOT NULL, track text NOT NULL CHECK (track IN ('A','B')),
    research_id uuid NOT NULL, view_name text NOT NULL, grant_sha text NOT NULL,
    case_state text NOT NULL DEFAULT 'OPEN', prior_run_id uuid REFERENCES m23_ab_case(run_id),
    UNIQUE(campaign,track,research_id,view_name)
);
CREATE TABLE IF NOT EXISTS m23_ab_call (
    id uuid PRIMARY KEY, run_id uuid NOT NULL REFERENCES m23_ab_case(run_id),
    step_key text NOT NULL, prompt_sha text NOT NULL, state text NOT NULL,
    input_bound integer NOT NULL, output_bound integer NOT NULL, reserved_micro bigint NOT NULL,
    charged_micro bigint NOT NULL, input_tokens bigint, output_tokens bigint, response_sha text,
    created_at timestamptz NOT NULL DEFAULT now(), settled_at timestamptz,
    UNIQUE(run_id,step_key)
);