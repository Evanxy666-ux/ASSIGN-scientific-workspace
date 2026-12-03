"""Verify the CPU preview migration graph without connecting to a database."""
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


BACKEND = Path(__file__).resolve().parents[2] / "backend"


def test_workspace3_migration_graph_is_complete():
    graph = ScriptDirectory.from_config(Config(str(BACKEND / "alembic-workspace3.ini")))
    head = graph.get_current_head()
    assert head == "0034_research_management"
    revisions = list(graph.iterate_revisions(head, "base"))
    assert len(revisions) == 34
    assert revisions[-1].down_revision is None


def test_restored_ddl_keeps_schema_without_instance_policy_grants():
    statements = {
        "schema.sql": "CREATE TABLE target_policies",
        "migrations/0008_scientific_dag.sql": "CREATE TRIGGER task_dependency_acyclic",
        "migrations/0010_syncraft_proposal.sql": "ALTER TABLE runs",
        "migrations/versions/0003_public_literature.py": "CREATE TABLE literature_results",
        "migrations/versions/0005_contacts_panels.py": "CREATE TABLE target_panels",
        "migrations/versions/0021_syncraft_batches.py": "CREATE TABLE syncraft_batches",
    }
    for filename, required in statements.items():
        source = (BACKEND / filename).read_text(encoding="utf-8")
        assert required in source, filename
        assert "INSERT INTO target_policies" not in source, filename
