"""Current CPU evidence and immutable historical slot dispositions; no GPU success."""
from alembic import op

revision = '0026_historical_evidence_reuse'
down_revision = '0025_launch_readiness'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''
      ALTER TABLE runs DROP CONSTRAINT runs_recipe_check;
      ALTER TABLE runs ADD CHECK(recipe IN ('REPLAY_A','LOCAL_PROFILE','LITERATURE_SEARCH','CONTACT_RECHECK',
        'SCIENCE_EVALUATION_V1','SYNCRAFT_PROPOSAL','HANDOFF_LOCAL_PREFLIGHT','PUBLIC_TARGET_ANNOTATION_V1',
        'SYNCRAFT_BATCH','SYNCRAFT_CATALOG','STRUCTURE_EXPORT','HISTORICAL_EVIDENCE_REVALIDATION'));
      ALTER TABLE runs DROP CONSTRAINT runs_evidence_scope_check;
      ALTER TABLE runs ADD CHECK(evidence_scope IN ('HISTORICAL_REPLAY','NEW_LOCAL_CPU','PUBLIC_LITERATURE',
        'NEW_CONTACTS_HISTORICAL_POSE','SCIENTIFIC_EVALUATION','GENERATION_PROPOSAL','LOCAL_EVALUATION_PREFLIGHT',
        'PUBLIC_TARGET_ANNOTATION','HISTORICAL_EVIDENCE_REVALIDATION'));
      CREATE TABLE research_root_slot_evidence_reuse (
        id uuid PRIMARY KEY, root_id uuid NOT NULL REFERENCES research_execution_roots(id), slot_id text NOT NULL,
        task_id uuid NOT NULL UNIQUE REFERENCES tasks(id), branch_run_id uuid NOT NULL REFERENCES runs(id),
        root_contract_sha256 text NOT NULL CHECK(length(root_contract_sha256)=64),
        compiler_request_sha256 text NOT NULL CHECK(length(compiler_request_sha256)=64),
        compiler_branch_sha256 text NOT NULL CHECK(length(compiler_branch_sha256)=64),
        unsigned_job_spec_sha256 text NOT NULL CHECK(length(unsigned_job_spec_sha256)=64),
        scientific_contract_sha256 text NOT NULL CHECK(length(scientific_contract_sha256)=64),
        seed integer NOT NULL CHECK(seed IN (17,29,43)),
        import_artifact_id uuid NOT NULL UNIQUE REFERENCES artifacts(id),
        import_artifact_sha256 text NOT NULL CHECK(length(import_artifact_sha256)=64),
        import_run_id uuid NOT NULL REFERENCES runs(id), import_task_id uuid NOT NULL UNIQUE REFERENCES tasks(id),
        import_execution_id uuid NOT NULL, receipt_artifact_id uuid NOT NULL UNIQUE REFERENCES artifacts(id),
        disposition text NOT NULL CHECK(disposition='SATISFIED_BY_REUSED_EVIDENCE'),
        binding jsonb NOT NULL, binding_sha256 text NOT NULL CHECK(length(binding_sha256)=64),
        created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(root_id,slot_id)
      );
      CREATE TRIGGER immutable_root_slot_evidence_reuse BEFORE UPDATE OR DELETE ON research_root_slot_evidence_reuse
        FOR EACH ROW EXECUTE FUNCTION reject_research_record_mutation();
      CREATE FUNCTION historical_reused_node(p_run uuid,p_node text) RETURNS boolean LANGUAGE sql STABLE AS $$
        WITH RECURSIVE excluded(node_key) AS (
          SELECT t.node_key FROM tasks t JOIN research_root_slot_evidence_reuse x ON x.task_id=t.id WHERE t.run_id=p_run
          UNION SELECT d.node_key FROM task_dependencies d JOIN excluded e ON d.depends_on=e.node_key WHERE d.run_id=p_run)
        SELECT EXISTS(SELECT 1 FROM excluded WHERE node_key=p_node)
      $$;
      CREATE FUNCTION reject_reused_node_execution() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF historical_reused_node(OLD.run_id,OLD.node_key) AND
          ((NEW.status IS DISTINCT FROM OLD.status AND NEW.status<>'PAUSED') OR
           NEW.attempt_count<>OLD.attempt_count OR NEW.execution_id<>OLD.execution_id) THEN
          RAISE EXCEPTION 'ROOT_SLOT_SATISFIED_BY_REUSED_EVIDENCE';
        END IF;
        RETURN NEW;
      END $$;
      CREATE TRIGGER historical_reused_node_no_execution BEFORE UPDATE ON tasks
        FOR EACH ROW EXECUTE FUNCTION reject_reused_node_execution();
      CREATE FUNCTION reject_reused_node_attempt() RETURNS trigger LANGUAGE plpgsql AS $$
      DECLARE original tasks%ROWTYPE;
      BEGIN
        SELECT * INTO original FROM tasks WHERE id=NEW.task_id;
        IF historical_reused_node(original.run_id,original.node_key) THEN
          RAISE EXCEPTION 'ROOT_SLOT_SATISFIED_BY_REUSED_EVIDENCE';
        END IF;
        RETURN NEW;
      END $$;
      CREATE TRIGGER historical_reused_node_no_attempt BEFORE INSERT ON task_attempts
        FOR EACH ROW EXECUTE FUNCTION reject_reused_node_attempt();
      CREATE TRIGGER historical_reused_node_no_intent BEFORE INSERT ON external_jobs
        FOR EACH ROW EXECUTE FUNCTION reject_reused_node_attempt();
    ''')


def downgrade():
    raise RuntimeError('Preserve historical evidence and immutable slot dispositions; restore reviewed backup')
