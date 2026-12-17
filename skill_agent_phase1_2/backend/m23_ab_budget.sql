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

-- Keep the original account and add the project progress track to the same ledger.
DO $migration$
BEGIN
    IF position('''P''' in pg_get_constraintdef((SELECT oid FROM pg_constraint
        WHERE conrelid='m23_ab_case'::regclass AND conname='m23_ab_case_track_check'))) = 0 THEN
        ALTER TABLE m23_ab_case DROP CONSTRAINT m23_ab_case_track_check;
        ALTER TABLE m23_ab_case ADD CONSTRAINT m23_ab_case_track_check CHECK(track IN ('A','B','P'));
    END IF;
END
$migration$;

CREATE TABLE IF NOT EXISTS m23_ab_fenced_run (
    run_id uuid PRIMARY KEY REFERENCES m23_ab_case(run_id),
    invocation_id uuid NOT NULL UNIQUE REFERENCES m23_ab_call(id),
    prompt_sha text NOT NULL UNIQUE CHECK(char_length(prompt_sha)=64),
    reserved_micro bigint NOT NULL CHECK(reserved_micro>0),
    reconciliation_sha text NOT NULL CHECK(char_length(reconciliation_sha)=64),
    fenced_at timestamptz NOT NULL DEFAULT now()
);

-- A retired writer may still be an old application binary. Enforce the sealed rows and
-- prohibited wire fingerprints at the database boundary for old and new applications.
CREATE OR REPLACE FUNCTION public.m23_protect_retired_writer() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $function$
DECLARE
    new_run uuid;
    old_run uuid;
BEGIN
    IF TG_TABLE_NAME = 'm23_ab_fenced_run' THEN
        RAISE EXCEPTION 'DELIVERY_FENCE_IS_PERMANENT';
    END IF;
    IF TG_OP <> 'DELETE' THEN
        IF TG_TABLE_NAME='m23_agent_run' THEN new_run=NEW.id; ELSE new_run=NEW.run_id; END IF;
        IF TG_TABLE_NAME IN ('m23_agent_invocation','m23_ab_call') THEN
            IF EXISTS (SELECT FROM public.m23_ab_fenced_run WHERE prompt_sha=NEW.prompt_sha) THEN
                RAISE EXCEPTION 'DELIVERY_UNKNOWN_WIRE_REPLAY_FORBIDDEN';
            END IF;
        END IF;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        IF TG_TABLE_NAME='m23_agent_run' THEN old_run=OLD.id; ELSE old_run=OLD.run_id; END IF;
    END IF;
    IF EXISTS (SELECT FROM public.m23_ab_fenced_run WHERE run_id IN (new_run,old_run)) THEN
        RAISE EXCEPTION 'DELIVERY_ORIGINAL_WRITER_FENCED';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END
$function$;

DO $guards$
DECLARE
    table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY['m23_agent_run','m23_agent_event','m23_agent_command',
                                      'm23_agent_invocation','m23_ab_case','m23_ab_call'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid=('public.'||table_name)::regclass
                       AND tgname='m23_retired_writer_guard') THEN
            EXECUTE format('CREATE TRIGGER m23_retired_writer_guard BEFORE INSERT OR UPDATE OR DELETE ON public.%I '
                  'FOR EACH ROW EXECUTE FUNCTION public.m23_protect_retired_writer()', table_name);
        END IF;
    END LOOP;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid='public.m23_ab_fenced_run'::regclass
                   AND tgname='m23_retired_writer_guard') THEN
        CREATE TRIGGER m23_retired_writer_guard BEFORE UPDATE OR DELETE ON public.m23_ab_fenced_run
            FOR EACH ROW EXECUTE FUNCTION public.m23_protect_retired_writer();
    END IF;
END
$guards$;
