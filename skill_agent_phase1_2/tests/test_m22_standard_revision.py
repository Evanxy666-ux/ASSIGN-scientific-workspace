"""Local synthetic 3B.1 equivalence, scoped revision and provenance tests."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from types import SimpleNamespace
from uuid import UUID
from zipfile import ZipFile

import pytest
from fastapi import HTTPException

from skill_agent_phase1_2.backend import m22_fresh_grant as fresh, m2_packages as registered
from skill_agent_phase1_2.scientific import m2_external_handoff as handoff, m2_prediction_package as packages
from skill_agent_phase1_2.scientific.contracts import digest
from skill_agent_phase1_2.tests import test_m22_fresh_grant as grants
from skill_agent_phase1_2.tests import test_m2_prediction_package as baseline


@pytest.fixture
def pair():
    case = baseline.PredictionPackages("test_native_contract")
    case.setUp()
    original = grants.grant()
    cid = str(UUID(int=605))
    case.s.update(id=grants.RID)
    case.c.update(id=cid, type="full length", canonical_positions=[1, 2, 3])
    case.m.update(id=original["molecule_id"], role="PARENT", full_inchikey=original["full_inchikey"])
    msa = b">test\nAGS\n"
    original.update(target=case.c["accession"], species=case.c["species"],
                    sequence_sha256=case.c["sequence_sha256"], msa_sha256=packages.fingerprint(msa))
    builds = []
    for version, enabled in ((1, False), (2, False), (2, True)):
        cfg = {**case.cfg, "potentials": enabled}
        raw, manifest = packages.compile_input(case.s, case.m, case.c, cfg, msa=msa, standard_version=version)
        with ZipFile(BytesIO(raw)) as z:
            run = json.loads(z.read("run_manifest.json"))
        builds.append(SimpleNamespace(raw=raw, manifest=manifest, config=cfg, run=run,
                                      sha=packages.fingerprint(raw), spec=digest(handoff.specification(manifest))))
    return original, cid, builds


def test_v2_science_identity_and_original_download(pair, monkeypatch):
    _, cid, (legacy, off, on) = pair
    assert len({legacy.spec, off.spec, on.spec}) == 3
    for p in (legacy, off, on):
        assert p.manifest["member_hashes"]["input.yaml"] == legacy.manifest["member_hashes"]["input.yaml"]
    assert legacy.spec == digest({k: legacy.manifest[k] for k in handoff.IDENTITY_FIELDS})
    assert "id" not in on.manifest["construct"]
    locals_ = [handoff.pending(grants.RID, "pkg", on.sha, on.manifest, registered_construct_id=i)
               for i in (cid, str(UUID(int=606)))]
    assert locals_[0]["registered_construct_id"] != locals_[1]["registered_construct_id"]
    assert locals_[0]["specification_sha256"] == locals_[1]["specification_sha256"] == on.spec
    assert handoff.pending(grants.RID, "pkg", on.sha, on.manifest)["authorization"] is None
    handoff.validate_standard_contract(on.manifest, on.config, on.run)
    with pytest.raises(ValueError, match="CONFIG_MISMATCH"):
        handoff.validate_standard_contract(on.manifest, on.config, off.run)
    def row(p):
        return dict(protocol="STANDARD", id=p.sha[:16], package_sha256=p.sha, seed=17,
                    molecule_id=p.manifest["molecule"]["id"], construct_id=cid)
    blobs = {p.sha: p.raw for p in (legacy, on)}
    monkeypatch.setattr(registered.history.cpu_references, "records", lambda *a: [row(legacy), row(on)])
    monkeypatch.setattr(registered, "get_blob", blobs.__getitem__)
    yaml = on.manifest["member_hashes"]["input.yaml"]
    with pytest.raises(ValueError, match="AMBIGUOUS"):
        registered.registered_standard_input(None, grants.RID, yaml)
    for p, value in ((legacy, False), (on, True)):
        spec = registered.registered_standard_input(None, grants.RID, yaml, package_sha256=p.sha)
        assert (spec["potentials"], spec["specification_sha256"]) == (value, p.spec)
    assert [p["potentials"] for p in registered.package_summaries(None, grants.RID)] == [False, True]


class RevisionDB(grants.FakeDB):
    def __init__(self):
        super().__init__()
        self.by_key = {}

    def ticket(self, conn, rid, kind, key, metadata):
        if (rid, kind, key) in self.by_key:
            return self.by_key[rid, kind, key], False
        self.by_key[rid, kind, key] = deepcopy(metadata)
        return super().ticket(conn, rid, kind, key, metadata)

    def execute(self, sql, params=()):
        if "content_sha256=" in sql:
            item = self.by_key.get(tuple(params))
            return grants.Rows([{"metadata": item}] if item else [])
        return super().execute(sql, params)


def test_one_revision_preserves_original_pin_science_and_history(pair, monkeypatch, tmp_path):
    orig, cid, (legacy, off, on) = pair
    db = RevisionDB()
    monkeypatch.setattr(fresh, "ticket", db.ticket)
    monkeypatch.setattr(fresh, "get_blob", lambda key: {legacy.sha: legacy.raw}[key])
    grant_pin = grants.env(monkeypatch, tmp_path, orig)
    fresh.activate(db)
    fresh.record_package(db, grants.RID, legacy.sha)
    db.ticket(db, grants.RID, registered.PACKAGE, legacy.sha,
              {"construct_id": cid, "molecule_id": orig["molecule_id"]})
    revision = dict(number=1, change="STANDARD_STRUCTURE_POTENTIALS_OFF_TO_ON",
                    original_grant_sha256=grant_pin, original_package_sha256=legacy.sha,
                    original_specification_sha256=legacy.spec, construct_id=cid)
    updated = {**orig, "schema": "assign.m22.fresh-grant.v2",
               "previous_grant_sha256": grant_pin, "input_revision": revision}
    wrong = {**updated, "expires_at": (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()}
    grants.env(monkeypatch, tmp_path, wrong)
    with pytest.raises(HTTPException, match="PRESERVE_INPUT_WINDOW"):
        fresh.activate(db)
    current = grants.env(monkeypatch, tmp_path, updated)
    fresh.activate(db)
    for invalid in ({**on.config, "mw_correction": True}, {**on.config, "sampling": 20}):
        with pytest.raises(HTTPException, match="ONLY_POTENTIALS"):
            fresh.record_package(db, grants.RID, on.sha, manifest=on.manifest, config=invalid, registered_construct_id=cid)
    for _ in range(2):
        fresh.record_package(db, grants.RID, on.sha, manifest=on.manifest, config=on.config, registered_construct_id=cid)
    with pytest.raises(HTTPException, match="ALREADY_PINNED"):
        fresh.record_package(db, grants.RID, off.sha, manifest=on.manifest, config=on.config, registered_construct_id=cid)
    assert sum(kind == fresh.PACKAGE for kind, _ in db.records) == 2
    assert not any(kind == fresh.LEDGER for kind, _ in db.records)
    for p in (legacy, on):
        assert fresh.original_zip(db, grants.RID, updated, [dict(name="input.zip", sha256=p.sha)])
    downgrade = {**orig, "previous_grant_sha256": current}
    grants.env(monkeypatch, tmp_path, downgrade)
    with pytest.raises(HTTPException, match="REVISION_CHANGED"):
        fresh.activate(db)
    reviewed = {**updated, "phase": "REVIEWED_RESULT", "previous_grant_sha256": current,
                "result_members_sha256": "1"*64, "result_transfer_sha256": "2"*64,
                "execution": {**grants.PROOF, "package_sha256": legacy.sha, "specification_sha256": on.spec}}
    grants.env(monkeypatch, tmp_path, reviewed)
    with pytest.raises(HTTPException, match="ORIGINAL_PACKAGE_REQUIRED"):
        fresh.activate(db)
    reviewed["execution"].update(package_sha256=on.sha)
    grants.env(monkeypatch, tmp_path, reviewed)
    fresh.activate(db)
    run = grants.native(reviewed)
    run.update(sequence_sha256=reviewed["sequence_sha256"], accession=reviewed["target"], species=reviewed["species"])
    run["registered_specification"].update(package_sha256=on.sha, specification_sha256=on.spec, construct_id=cid)
    run["construct_id"] = cid
    run["execution_evidence"].update(reviewed["execution"], standard_witness_verified=True)
    assert fresh.verified_run(reviewed, run)
    run["poses"][0].update(native_chemistry={"evidence_version": 1})
    assert not fresh.verified_run(reviewed, run)
    run["poses"][0]["native_chemistry"]["evidence_version"] = 2
    run["execution_evidence"]["standard_witness_verified"] = False
    assert not fresh.verified_run(reviewed, run)
