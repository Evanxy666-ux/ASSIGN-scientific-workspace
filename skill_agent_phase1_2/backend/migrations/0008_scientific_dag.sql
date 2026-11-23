-- Existing tasks and attempts keep their identifiers and execution directories.
ALTER TABLE runs DROP CONSTRAINT runs_recipe_check;
ALTER TABLE runs ADD CHECK (recipe IN ('REPLAY_A','LOCAL_PROFILE','LITERATURE_SEARCH','CONTACT_RECHECK','SCIENCE_EVALUATION_V1'));
ALTER TABLE runs DROP CONSTRAINT runs_evidence_scope_check;
ALTER TABLE runs ADD CHECK (evidence_scope IN ('HISTORICAL_REPLAY','NEW_LOCAL_CPU','PUBLIC_LITERATURE','NEW_CONTACTS_HISTORICAL_POSE','SCIENTIFIC_EVALUATION'));
ALTER TABLE tasks DROP CONSTRAINT tasks_run_id_key;
ALTER TABLE tasks ADD COLUMN node_key text NOT NULL DEFAULT '__legacy__';
ALTER TABLE tasks ADD COLUMN parameters jsonb NOT NULL DEFAULT '{}';
ALTER TABLE tasks ADD COLUMN required_capability text;
UPDATE tasks SET required_capability=kind;
ALTER TABLE tasks ALTER COLUMN required_capability SET NOT NULL;
-- A default preserves old INSERTs; claim falls back to kind for legacy nodes.
ALTER TABLE tasks ALTER COLUMN required_capability SET DEFAULT '__legacy__';
ALTER TABLE tasks ADD COLUMN next_check_at timestamptz;
ALTER TABLE tasks ADD COLUMN lease_mode text NOT NULL DEFAULT 'EXECUTE' CHECK (lease_mode IN ('EXECUTE','RECONCILE'));
ALTER TABLE tasks ADD COLUMN resume_status text;
ALTER TABLE tasks ADD COLUMN error_code text;
ALTER TABLE tasks ADD COLUMN result jsonb NOT NULL DEFAULT '{}';
ALTER TABLE tasks ADD UNIQUE (run_id,node_key);
ALTER TABLE tasks ADD CHECK (node_key ~ '^[a-zA-Z0-9_.:-]+$');
ALTER TABLE task_attempts ADD COLUMN reconciliation_count integer NOT NULL DEFAULT 0;
CREATE INDEX tasks_reconciliation_due ON tasks(next_check_at) WHERE status='WAITING_EXTERNAL';
CREATE TABLE task_dependencies (
 run_id uuid NOT NULL REFERENCES runs(id), node_key text NOT NULL, depends_on text NOT NULL,
 PRIMARY KEY(run_id,node_key,depends_on), CHECK(node_key<>depends_on),
 FOREIGN KEY(run_id,node_key) REFERENCES tasks(run_id,node_key),
 FOREIGN KEY(run_id,depends_on) REFERENCES tasks(run_id,node_key)
);
CREATE FUNCTION validate_task_dependency() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 PERFORM id FROM runs WHERE id=NEW.run_id FOR UPDATE;
 IF EXISTS (
   WITH RECURSIVE ancestors(node_key) AS (
     SELECT NEW.depends_on
     UNION
     SELECT d.depends_on FROM task_dependencies d JOIN ancestors a ON d.node_key=a.node_key
       WHERE d.run_id=NEW.run_id
   ) SELECT 1 FROM ancestors WHERE node_key=NEW.node_key
 ) THEN RAISE EXCEPTION 'TASK_DEPENDENCY_CYCLE' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER task_dependency_acyclic BEFORE INSERT OR UPDATE ON task_dependencies
 FOR EACH ROW EXECUTE FUNCTION validate_task_dependency();
