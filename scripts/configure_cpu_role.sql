-- Run with psql -X --set=app_role=ROLE --set=m1_database=DATABASE -f this-file.
-- Connect using the migration owner. The runtime role must already exist.
-- This grants only the permissions required by the local CPU research workflow.
\set ON_ERROR_STOP on
BEGIN;

SELECT set_config('assign.cpu_app_role', :'app_role', true) AS configured_role,
       set_config('assign.cpu_database', :'m1_database', true) AS configured_db
\gset
DO $configure$
DECLARE
    app_role text := current_setting('assign.cpu_app_role');
    db_name text := current_database();
    runtime_role pg_roles%ROWTYPE;
    event_sequence regclass;
    protected_table text;
BEGIN
    IF current_setting('assign.cpu_database') <> db_name
       OR db_name IN ('postgres','assign','template0','template1')
       OR inet_server_port() = 15432
       OR inet_server_addr() IS NULL
       OR host(inet_server_addr()) NOT IN ('127.0.0.1','::1') THEN
        RAISE EXCEPTION 'Select a dedicated loopback CPU database';
    END IF;
    SELECT * INTO STRICT runtime_role FROM pg_roles WHERE rolname = app_role;
    IF NOT runtime_role.rolcanlogin OR runtime_role.rolsuper OR runtime_role.rolcreatedb
       OR runtime_role.rolcreaterole OR runtime_role.rolreplication OR runtime_role.rolbypassrls
       OR app_role = current_user OR app_role LIKE 'pg\_%'
       OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = runtime_role.oid)
       OR has_schema_privilege(app_role, 'public', 'CREATE') THEN
        RAISE EXCEPTION 'Select a dedicated non-owner application login without existing elevated roles';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.alembic_version WHERE version_num = '0034_research_management') THEN
        RAISE EXCEPTION 'Run the CPU workspace migrations first';
    END IF;
    FOREACH protected_table IN ARRAY ARRAY['budget_reservations','approvals','external_jobs','tasks'] LOOP
        IF has_table_privilege(app_role, 'public.' || protected_table, 'INSERT,UPDATE,DELETE') THEN
            RAISE EXCEPTION 'The CPU role already has external execution or approval permissions';
        END IF;
    END LOOP;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', db_name, app_role);
    EXECUTE format('GRANT USAGE ON SCHEMA public TO %I', app_role);
    EXECUTE format('GRANT SELECT ON public.alembic_version, public.researches, public.research_metadata,
        public.research_management_events, public.input_batches, public.source_records, public.molecules,
        public.chemical_entities, public.source_chemical_bindings, public.selection_sets,
        public.idempotency_keys, public.events, public.artifacts, public.evidence,
        public.candidate_recommendations, public.candidate_selection_decisions,
        public.optimization_portfolios, public.study_stage_reports TO %I', app_role);
    EXECUTE format('GRANT INSERT ON public.researches, public.research_metadata, public.research_management_events,
        public.input_batches, public.source_records, public.molecules, public.chemical_entities,
        public.source_chemical_bindings, public.selection_sets, public.idempotency_keys,
        public.events, public.artifacts, public.candidate_recommendations,
        public.candidate_selection_decisions, public.optimization_portfolios, public.study_stage_reports TO %I', app_role);
    EXECUTE format('GRANT UPDATE ON public.research_metadata TO %I', app_role);
    -- SELECT FOR UPDATE in metadata updates requires UPDATE on at least one column.
    EXECUTE format('GRANT UPDATE (name) ON public.researches TO %I', app_role);
    EXECUTE format('GRANT SELECT, INSERT ON public.external_handoffs, public.external_handoff_results,
        public.external_handoff_events TO %I', app_role);
    EXECUTE format('GRANT UPDATE (state, version, updated_at) ON public.external_handoffs TO %I', app_role);
    FOR event_sequence IN
        SELECT pg_get_serial_sequence('public.' || table_name, 'id')::regclass
          FROM (VALUES ('research_management_events'), ('events'), ('external_handoff_events')) AS journal(table_name)
    LOOP
        IF event_sequence IS NOT NULL THEN
            EXECUTE format('GRANT USAGE ON SEQUENCE %s TO %I', event_sequence, app_role);
        END IF;
    END LOOP;
END;
$configure$;
COMMIT;
