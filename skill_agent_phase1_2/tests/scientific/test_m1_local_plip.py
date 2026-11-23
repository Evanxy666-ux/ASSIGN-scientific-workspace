"""Real optical-isomer, residue-number and structure-format fixtures for the optional CPU tool."""
import hashlib
import json
import os
from pathlib import Path

import pytest

from skill_agent_phase1_2.scientific.m1_plip import analyze, compare, parse_xml

EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "cpu_plip"


def example():
    fields = json.loads((EXAMPLE / "selection.json").read_bytes())
    fields["structure_text"] = (EXAMPLE / "complex.pdb").read_text()
    fields["ligand_sdf"] = (EXAMPLE / "ligand.sdf").read_text()
    return fields


def available():
    return bool(os.environ.get("ASSIGN_PLIP_PYTHON") or os.environ.get("ASSIGN_PLIP_WSL_PYTHON"))


def workdir(base, name):
    p = base / name
    p.mkdir()
    return p


def test_xml_entity_declarations_are_rejected():
    with pytest.raises(ValueError, match="PLIP_XML_REJECTED"):
        parse_xml(b'<!DOCTYPE foo><report/>', [])


def test_missing_runtime_explained(tmp_path, monkeypatch):
    for key in ("ASSIGN_PLIP_PYTHON", "ASSIGN_PLIP_WSL_DISTRO", "ASSIGN_PLIP_WSL_PYTHON"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ValueError, match="PLIP_RUNTIME_NOT_CONFIGURED"):
        analyze(example(), workdir(tmp_path, "unconfigured"))


@pytest.mark.skipif(not available(), reason="Configured PLIP runtime required")
def test_real_formats_mapped_xml_and_consensus(tmp_path):
    pdb = example()
    cif = dict(pdb, structure_format="mmcif", structure_text=(EXAMPLE / "complex.cif").read_text())
    results = []
    for n, payload in enumerate((pdb, cif)):
        d = workdir(tmp_path, str(n))
        result = analyze(payload, d)
        assert result["status"] == "PASS" and result["provenance"] == "REAL_COMPUTED"
        assert len(result["atom_mapping"]) == 10
        assert result["canonical_coverage"] == [1, 2]
        assert result["contact_count"] > 0
        assert {(c["canonical_position"], c["auth_seq_id"], c["aa"], c["chain"])
                for c in result["contacts"]} == {(2, 11, "L", "R")}
        for item in result["files"].values():
            assert hashlib.sha256((d / item["filename"]).read_bytes()).hexdigest() == item["sha256"]
        assert result["tool_versions"]["plip"] and result["tool_sha256"]["interpreter"]
        parsed = parse_xml((d / "report.xml").read_bytes(), result["residue_mapping"])
        assert parsed["contacts"] == result["contacts"] and not parsed["execution_verified"]
        with pytest.raises(ValueError, match="NOT_COMPARABLE"):
            compare(parsed, result)
        results.append(result)
    assert compare(*results)["j_res"] == 1.0
    empty = dict(results[0], contacts=[])
    assert compare(empty, empty)["j_res"] is None
    with pytest.raises(ValueError, match="NOT_COMPARABLE"):
        compare(results[0], dict(results[1], provenance="SIMULATED"))
    with pytest.raises(ValueError, match="NO_COMPARABLE_COVERAGE"):
        compare(results[0], dict(results[1], canonical_coverage=[3]))


@pytest.mark.skipif(not available(), reason="Configured PLIP runtime required")
@pytest.mark.parametrize("case,error", [
    ("enantiomer", "PLIP_LIGAND_STEREO_OR_IDENTITY"),
    ("coordinates", "PLIP_COORDINATE_MAPPING_AMBIGUOUS"),
    ("missing_sidechain", "PLIP_INCOMPLETE_OR_NONSTANDARD_RESIDUE"),
    ("wrong_chain", "PLIP_RECEPTOR_CHAIN_AMBIGUOUS"),
    ("wrong_sequence", "PLIP_CANONICAL_SEQUENCE_MISMATCH"),
])
def test_real_tool_rejects_unbound_inputs(tmp_path, case, error):
    data = example()
    if case == "enantiomer":
        data["ligand_smiles"] = data["ligand_smiles"].replace("@H", "@@H")
    elif case == "coordinates":
        lines = data["structure_text"].splitlines(True)
        index = next(i for i, line in enumerate(lines) if line.startswith("HETATM"))
        line = lines[index]
        lines[index] = line[:30] + f"{float(line[30:38])+1:8.3f}" + line[38:]
        data["structure_text"] = "".join(lines)
    elif case == "missing_sidechain":
        data["structure_text"] = "".join(line for line in data["structure_text"].splitlines(True)
                                         if not (line.startswith("ATOM") and line[17:20] == "LEU"
                                                 and line[12:16].strip() in {"CG", "CD1", "CD2"}))
    elif case == "wrong_chain":
        data["protein_chain"] = "MISSING"
    else:
        data["canonical_sequence"] = "GG"
    d = workdir(tmp_path, "refused")
    with pytest.raises(ValueError, match=error):
        analyze(data, d)
    assert not (d / "plip-evidence.json").exists()
