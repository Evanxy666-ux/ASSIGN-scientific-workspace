"""Offline, synthetic examples for observability, thresholds, direction and retention."""
import json
from math import dist
import subprocess
import sys
from pathlib import Path
import pytest

from skill_agent_phase1_2.scientific.geometry_contacts import (
    distance_analysis, POS, NEG, UNKNOWN, THRESHOLDS, PROTOCOL)
from skill_agent_phase1_2.scientific.contact_comparison import compare, orient
from fastapi import HTTPException
from skill_agent_phase1_2.backend.cpu_contact_analyses import router, check_comparison_budget
from skill_agent_phase1_2.backend.cpu_evidence_report import verify_contact_sources


def line(number, name, residue, chain, position, xyz, *, element=None, alt=" ", occupancy=1, het=False, insertion=" "):
    return (f"{'HETATM' if het else 'ATOM':6}{number:5d} {name:>4}{alt}{residue:>3} {chain}{position:4d}{insertion}   "
            + "".join(f"{x:8.3f}" for x in xyz)
            + f"{occupancy:6.2f}{0:6.2f}          {(element or name[0]):>2}\n")


def inputs(nearest=4.0,partial=False):
    q={"model":1,"receptor_chain":"R","ligand":{"chain":"L","auth_seq_id":410,
         "insertion_code":"","resname":"LIG","heavy_atoms":1},"ligand_names":["C1"],
         "mapping":[{"canonical_position":27,"aa":"A","chain":"R","auth_seq_id":6,"insertion_code":"A"},
                    {"canonical_position":35,"aa":"A","chain":"R","auth_seq_id":None,"insertion_code":""}]}
    rows=[line(i,name,"ALA","R",6,(nearest+i,0,0),insertion="A") for i,name in
          enumerate(("N","CA","C","O","CB")) if not (partial and name=="CB")]
    rows += [line(10,"C1","LIG","L",410,(0,0,0),het=True),
             line(11,"C1","LIG","Q",410,(nearest,0,0),het=True),
             line(12,"H1","ALA","R",6,(0,0,0),insertion="A",element="D")]
    return q,"".join(rows).encode()


def test_real_threshold_inclusion_and_partial_negative():
    q,raw=inputs()
    rows=distance_analysis(raw,"pdb",q)["rows"]
    assert rows[0]["states"]=={"3.5":NEG,"4.0":POS,"4.5":POS,"5.0":POS}
    assert rows[0]["protein_atom"]=="N" and rows[0]["ligand_atom"]=="C1"
    assert rows[0]["distance_angstrom"]==dist((4,0,0),(0,0,0))
    assert set(rows[1]["states"].values())=={UNKNOWN}
    q,raw=inputs(4.001,partial=True)
    row=distance_analysis(raw,"pdb",q)["rows"][0]
    assert row["states"]["4.0"]==UNKNOWN and row["states"]["4.5"]==POS
    assert row["missing_atoms"]==["CB"]


def test_tied_alternates_are_not_spliced():
    q,raw=inputs(6)
    raw=raw.replace(line(0,"N","ALA","R",6,(6,0,0),insertion="A").encode(),
                    (line(13,"N","ALA","R",6,(3.9,0,0),alt="A",occupancy=.5,insertion="A")+
                     line(14,"N","ALA","R",6,(4.1,0,0),alt="B",occupancy=.5,insertion="A")).encode())
    row=distance_analysis(raw,"pdb",q)["rows"][0]
    assert row["states"]["4.0"]==UNKNOWN and row["states"]["4.5"]==POS


def test_ligand_and_mapping_identity():
    q,raw=inputs()
    q["ligand"]["chain"]="Z"
    with pytest.raises(ValueError,match="INCOMPLETE"):
        distance_analysis(raw,"pdb",q)
    q,raw=inputs()
    q["mapping"][0]["aa"]="V"
    assert distance_analysis(raw,"pdb",q)["rows"][0]["reason"]=="RESIDUE_IDENTITY_MISMATCH"


def analysis(ident, role, states, method="HEAVY_ATOM_DISTANCE"):
    return dict(id=ident,pose_id="pose-"+ident,pose_label=ident,source_type="SYNTHETIC_FIXTURE",
        accession="test",research_id="study",version_id="screen",sequence_sha256="sequence",
        protocol=PROTOCOL,scope_contract="scope",region="canonical",method=method,status="COMPUTED",
        role=role,provenance="SIMULATED",rows=[{"canonical_position":i,"states":
            {**{str(t):s for t in THRESHOLDS},"plip":s},"reason":"fixture"} for i,s in states.items()])


def test_high_jaccard_and_low_retention_are_independent():
    a=analysis("a","CANDIDATE", {i:POS for i in range(1,11)})
    b=analysis("b","REFERENCE",{i:POS for i in range(10,20)})
    value=compare(a,b,4)
    assert value["jaccard"]==1 and value["common_coverage"]==[10]
    assert value["left"]["retention_ratio"]==value["right"]["retention_ratio"]==.1
    assert len(value["excluded"])==18 and value["left"]["retained"]==[10]


def test_empty_zero_unknown_and_reversal():
    a=analysis("a","CANDIDATE",{1:POS,2:NEG,3:POS})
    b=analysis("b","REFERENCE",{1:NEG,2:POS,3:UNKNOWN})
    result=compare(a,b,4)
    assert result["jaccard"]==0 and result["union_size"]==2
    assert result["left"]["retention_ratio"]==.5 and result["right"]["retention_ratio"]==1
    swapped=orient(result,"b")
    assert swapped==compare(b,a,4)
    assert result["left"]["role"]=="CANDIDATE"
    b=analysis("b","REFERENCE",{1:UNKNOWN,2:UNKNOWN,3:UNKNOWN})
    result=compare(a,b,4)
    assert result["jaccard"] is None and result["reason"]=="NO_COMMON_DECIDABLE_SCOPE"
    assert result["left"]["retention_ratio"]==0 and result["right"]["retention_ratio"] is None
    result=compare(analysis("a","CANDIDATE",{1:NEG}),analysis("b","REFERENCE",{1:NEG}),4)
    assert result["reason"]=="EMPTY_POSITIVE_UNION" and result["jaccard"] is None


def test_sensitivity_changes_coverage_and_no_mixed_methods():
    a=analysis("a","CANDIDATE",{1:UNKNOWN,2:NEG})
    b=analysis("b","REFERENCE",{1:POS,2:NEG})
    a["rows"][0]["states"]["4.5"]=POS
    assert compare(a,b,4)["common_coverage"]==[2]
    assert compare(a,b,4.5)["common_coverage"]==[1,2]
    b["method"]="PLIP_CHEMICAL"
    with pytest.raises(ValueError,match="MISMATCH"):
        compare(a,b,4)
    a["method"]=b["method"]
    a["tool_sha256"]=b["tool_sha256"]={"tool":"fixture"}
    a["method_version"]=b["method_version"]="fixture-version"
    assert compare(a,b,None)["threshold"] is None
    with pytest.raises(ValueError,match="MISMATCH"):
        compare(a,b,4)


def test_frozen_mmcif_coordinates_and_rigid_transform():
    q,raw=inputs(3.9)
    tags="group_PDB id type_symbol label_atom_id label_comp_id auth_asym_id auth_seq_id pdbx_PDB_ins_code Cartn_x Cartn_y Cartn_z occupancy"
    cif="data_fixture\nloop_\n"+"\n".join("_atom_site."+t for t in tags.split())+"\n"
    for row in raw.decode().splitlines():
        # Apply the same reversible rotation and translation to all coordinates.
        x,y,z=[float(row[i:i+8]) for i in (30,38,46)]
        cif+=" ".join([row[:6].strip(),row[6:11].strip(),row[76:78].strip(),row[12:16].strip(),
            row[17:20].strip(),row[21],row[22:26].strip(),row[26].strip() or "?",
            str(8-y),str(2+x),str(z-3),row[54:60].strip()])+"\n"
    first=distance_analysis(raw,"pdb",q)["rows"][0]
    second=distance_analysis(cif.encode(),"mmcif",q)["rows"][0]
    assert first["distance_angstrom"]==pytest.approx(second["distance_angstrom"])
    assert first["states"]==second["states"] and first["protein_atom"]==second["protein_atom"]


def test_bounded_worker_subprocess_uses_module_and_temporary_directory(tmp_path):
    q,raw=inputs()
    (tmp_path/"structure").write_bytes(raw)
    (tmp_path/"review.json").write_text(json.dumps(q))
    root=Path(__file__).resolve().parents[2]
    run=subprocess.run([sys.executable,"-B","-m","skill_agent_phase1_2.scientific.geometry_worker",
                        str(tmp_path),"pdb"],cwd=root,capture_output=True,timeout=10)
    assert run.returncode==0,run.stderr.decode()
    result=json.loads((tmp_path/"result.json").read_bytes())
    assert result["rows"][0]["distance_angstrom"]==4


def test_distinct_pair_and_threshold_caps_apply_across_contract_versions():
    pairs=[["1","2"],["1","3"],["2","3"]]
    rows=[{"pose_pair":p,"threshold":t} for p in pairs for t in THRESHOLDS]
    with pytest.raises(HTTPException) as err:
        check_comparison_budget(rows,"HEAVY_ATOM_DISTANCE",pairs[0],4)
    assert err.value.status_code==409 and err.value.detail=="CONTACT_COMPARISON_ROW_LIMIT"
    with pytest.raises(HTTPException) as err:
        check_comparison_budget(rows[:1],"HEAVY_ATOM_DISTANCE",pairs[0],3.5)
    assert err.value.detail=="CONTACT_PAIR_THRESHOLD_BUDGET_ALREADY_USED"
    with pytest.raises(HTTPException) as err:
        check_comparison_budget(rows[:-1],"HEAVY_ATOM_DISTANCE",["3","4"],5)
    assert err.value.detail=="CONTACT_COMPARISON_PAIR_LIMIT"
    with pytest.raises(HTTPException) as err:
        check_comparison_budget([{"pose_pair":p,"threshold":None} for p in pairs],"PLIP_CHEMICAL",pairs[0],None)
    assert err.value.detail=="CONTACT_COMPARISON_ROW_LIMIT"


def test_report_freeze_rejects_an_unrelated_research_blob(monkeypatch):
    payload={"research_id":"wrong","version_id":"v","matrix":[]}
    row={**payload,"id":"c","result_sha256":"a"*64}
    monkeypatch.setattr("skill_agent_phase1_2.backend.cpu_evidence_report.get_blob",
                        lambda checksum:json.dumps(payload).encode())
    with pytest.raises(HTTPException) as err:
        verify_contact_sources({"method_comparisons":[row]},"study","v")
    assert err.value.detail=="REPORT_METHOD_RESULT_DRIFT"


def test_routes_are_scoped_and_have_no_file_path_or_review_upload():
    paths=[r.path for r in router(None,None).routes]
    assert len(paths)==5 and all(p.startswith("/api/v1/researches/{rid}/cpu/") for p in paths)
    assert not any("import" in p for p in paths)


def test_registered_comparison_resolves_immutable_cache_before_quota(monkeypatch):
    from hashlib import sha256
    from types import SimpleNamespace
    from skill_agent_phase1_2.backend import cpu_contact_analyses as service

    left = analysis("a", "CANDIDATE", {1:POS, 2:POS, 3:UNKNOWN})
    right = analysis("b", "REFERENCE", {1:POS, 2:NEG, 3:POS})
    left["result_sha256"], right["result_sha256"] = "a"*64, "b"*64
    body = SimpleNamespace(left_id="a", right_id="b", threshold=4.0)
    swapped = SimpleNamespace(left_id="b", right_id="a", threshold=4.0)
    blobs, saved = {}, []

    def write(raw):
        checksum=sha256(raw).hexdigest()
        blobs[checksum]=raw
        return checksum

    def register(conn, rid, kind, key, doc):
        record = {**doc, "id":"immutable-record"}
        saved.append(record)
        return record, True

    monkeypatch.setattr(service, "comparison_inputs", lambda *args:[left,right])
    monkeypatch.setattr(service, "records", lambda *args:saved)
    monkeypatch.setattr(service, "ticket", register)
    monkeypatch.setattr(service, "put_blob", write)
    monkeypatch.setattr(service, "get_blob", blobs.__getitem__)
    assert service.find_comparisons(None,"study",body) == {"comparison":None,"sensitivity":[]}
    created = service.compare_registered(None,"study",body)
    assert created["cache_hit"] is False
    monkeypatch.setattr(service, "check_comparison_budget", lambda *args:pytest.fail("cache charged"))
    repeated = service.compare_registered(None,"study",swapped)
    read = service.find_comparisons(None,"study",swapped)
    assert len(saved)==1 and repeated["cache_hit"] is True
    assert read["comparison"] == repeated
    assert read["sensitivity"][0]["left"]==[1,2]
    assert repeated["right"]["analysis_id"]=="a"
    assert repeated["excluded"][0]["right"]==UNKNOWN
    assert created["excluded"][0]["left"]==UNKNOWN
    assert repeated["result_sha256"] == created["result_sha256"]
    def own_result(conn, rid, ident, kind):
        assert (rid, ident, kind) == ("study",created["id"],service.PAIR)
        return saved[0]
    monkeypatch.setattr(service, "owned", own_result)
    replayed = service.replay_comparison(None,"study",body,{**created,"jaccard":0.0})
    assert replayed == {**created,"cache_hit":True}
    saved[0]["jaccard"]=0.0
    with pytest.raises(HTTPException, match="METHOD_RESULT_ARTIFACT_DRIFT"):
        service.replay_comparison(None,"study",body,created)
    with pytest.raises(HTTPException, match="METHOD_RESULT_ARTIFACT_DRIFT"):
        service.compare_registered(None,"study",body)
