"""External-source grants must bind original scientific bytes and a unique local object."""
from unittest.mock import patch
import pytest
from fastapi import HTTPException
from skill_agent_phase1_2.backend import m22_external_source as source, m22_fresh_grant as fresh
from skill_agent_phase1_2.tests.test_m22_fresh_grant import grant


def source_grant(phase="INPUT_ONLY"):
    data = grant(phase)
    data.update(schema=fresh.SOURCE_SCHEMA, environment="formal-rehearsal", methods=[])
    b = {k:"a" * 64 for k in fresh.SOURCE_KEYS if k.endswith("sha256")}
    b.update(release_sha="1" * 40, external_research_id=data["research_id"], attempt_id="attempt-A")
    if phase == "REVIEWED_RESULT":
        b["package_sha256"] = data["execution"]["package_sha256"]
        data["execution"]["specification_sha256"] = b["specification_sha256"]
    data["external_source"] = b
    return data


@pytest.mark.parametrize("phase", ["INPUT_ONLY", "REVIEWED_RESULT"])
def test_separately_pinned_phases(phase):
    data = source_grant(phase)
    assert fresh.validate(data, "formal-rehearsal") == data
    for wrong in ("candidate", "formal"):
        with pytest.raises(HTTPException):
            fresh.validate(data, wrong)
    with pytest.raises(HTTPException):
        fresh.validate(grant(), "formal-rehearsal")
    with pytest.raises(HTTPException):
        fresh.validate({**data, "methods":["plip"]}, "formal-rehearsal")


def test_result_pin_does_not_follow_replaced_source():
    data = source_grant("REVIEWED_RESULT")
    data["execution"]["specification_sha256"] = "2" * 64
    with pytest.raises(HTTPException, match="FRESH_EXTERNAL_EXECUTION_SCOPE"):
        fresh.validate(data, "formal-rehearsal")


def test_no_caller_controlled_archive_or_package_generation():
    data = source_grant()
    path = f"/api/v1/researches/{data['research_id']}/cpu/binding-predictions/"
    with patch.object(fresh, "active", return_value=data):
        assert fresh.http_write(path+"reviewed-source", "POST") is None
        with pytest.raises(HTTPException):
            fresh.http_write(path+"packages", "POST")
        with pytest.raises(HTTPException):
            fresh.http_write(path+"analysis-jobs", "POST")


def test_separate_local_object_ids_and_ambiguous_matches():
    g=source_grant()
    study={"target_accession":g["target"], "species":g["species"]}
    ligand={"id":"external_parent","role":"PARENT","identity_hash":"complete","full_inchikey":g["full_inchikey"],"smiles":"test"}
    m={"molecule":ligand}
    parent={**ligand,"id":g["molecule_id"],"grade":"A"}
    ct={"type":"full length","sequence_sha256":"s","accession":g["target"],"species":g["species"],
        "sequence":"ABC","canonical_positions":[1,2,3]}
    c={**ct, "id":"local-only-construct"}
    args=(study,{parent["id"]:parent})
    assert source.resolve_local(*args,[],g,m,ct) == (parent,None)
    assert source.resolve_local(*args,[c],g,m,ct) == (parent,c)
    with pytest.raises(HTTPException):
        source.resolve_local(study,{parent["id"]:parent,"other":{**parent,"id":"other"}},[],g,m,ct)
    for wrong in ([c,{**c,"id":"other"}],[{**c,"canonical_positions":[1,2,9]}]):
        with pytest.raises(HTTPException):
            source.resolve_local(*args,wrong,g,m,ct)
    with pytest.raises(HTTPException):
        source.resolve_local(study,{parent["id"]:{**parent,"smiles":"other stereochemistry"}},[],g,m,ct)
