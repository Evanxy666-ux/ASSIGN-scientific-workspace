"""Admit an operator-reviewed external input on a separately authorized local deployment."""
import os
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from . import m22_fresh_grant as fresh
from . import m2_historical_assets, m2_packages
from .cpu_research import ticket
from .cpu_storage import put_blob, sha
from .m22_input_preflight import validate_members
from .m22_validation import reserve
from ..scientific import m2_external_handoff
from ..scientific.contracts import digest
from ..scientific.m2_boltz_yaml import load_sequences
from ..scientific.m2_uploads import Expansion, strict_json, zip_members


def read_pinned(path, expected, limit):
    path = Path(path)
    fresh.require(path.is_absolute() and not str(path).startswith(("\\\\", "//")), "FRESH_SOURCE_OPERATOR_PATH_REQUIRED")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    fresh.require(len(data) <= limit and sha(data) == expected, "FRESH_SOURCE_ORIGINAL_DIGEST")
    return data


def reviewed_source(grant):
    """Only a deployment-pinned document can name files. No path comes from a web request."""
    scope = grant["external_source"]
    pins = strict_json(read_pinned(os.environ.get("ASSIGN_M22_EXTERNAL_SOURCE_PINSET", ""),
                                   scope["pinset_sha256"], 128 * 1024))["hashes"]

    def original(key, limit):
        return read_pinned(pins[key]["path"], pins[key]["sha256"], limit)

    def same(value, expected):
        fresh.require(value == expected, "FRESH_EXTERNAL_SOURCE_CONFLICT")

    package = original("user_standard_on", 16 * 1024 * 1024)
    raw_handoff = original("external_user_handoff", 512 * 1024)
    handoff = strict_json(raw_handoff)
    p3 = strict_json(original("p3_scientific_review", 2 * 1024 * 1024))
    independent = strict_json(original("stage5_independent_admission", 2 * 1024 * 1024))
    with ZipFile(BytesIO(package)) as archive:
        files = dict(zip_members(archive, Expansion()))
    manifest = strict_json(files["manifest.json"])
    validate_members(files, manifest)
    config = strict_json(files["prediction_config.json"])
    run = strict_json(files["run_manifest.json"])
    m2_external_handoff.validate_standard_contract(manifest, config, run)
    spec_hash = digest(m2_external_handoff.specification(manifest))
    original_handoff = m2_external_handoff.pending(manifest["research_id"], handoff["package_id"], sha(package),
                                                   manifest, registered_construct_id=handoff["registered_construct_id"])
    same(handoff, original_handoff)
    same((p3["status"], independent["status"]), ("PASS", "PASS"))
    same((sha(package), spec_hash, pins["native"]["sha256"], pins["p3_scientific_review"]["sha256"],
          pins["stage5_independent_admission"]["sha256"], manifest["research_id"]),
         tuple(scope[k] for k in ("package_sha256", "specification_sha256", "native_sha256",
                                   "p3_sha256", "reviewer_sha256", "external_research_id")))
    same((p3["native"]["sha256"], independent["source"]["native"], independent["source"]["gate_p3"]),
         (scope["native_sha256"], scope["native_sha256"], scope["p3_sha256"]))
    same((p3["frozen_specification_sha256"], p3["attempt_id"], p3["native"]["verified_actual_seed"]),
         (spec_hash, scope["attempt_id"], grant["seed"]))
    same((independent["research_id"], independent["construct_id"], independent["molecule_id"],
          independent["full_inchikey"], independent["verified_result_seed"]),
         (manifest["research_id"], handoff["registered_construct_id"], manifest["molecule"]["id"],
          grant["full_inchikey"], grant["seed"]))
    proof = independent["execution_proof"]
    for key, value in {"attempt_id":scope["attempt_id"], "package_sha256":sha(package),
                       "specification_sha256":spec_hash, "receipt_sha256":p3["native"]["runtime_receipt_sha256"],
                       "input_yaml_sha256":sha(files["input.yaml"])}.items():
        same(proof[key], {"equal":True, "required":value, "run_evidence":value})
    same(config["potentials"], True)
    fields = load_sequences(files["input.yaml"])
    lines = files["protein.fasta"].decode("ascii").splitlines()
    same((lines[0].startswith(">"), "".join(lines[1:]), fields["smiles"]), (True, fields["sequence"], manifest["molecule"]["smiles"]))
    source = manifest["construct"]
    positions = strict_json(files["residue-mapping.json"])
    same((manifest["seed"], source["type"], source["accession"], source["species"].casefold(),
          source["sequence_sha256"], sha(fields["sequence"].encode()), sha(files["msa.a3m"]), positions),
         (grant["seed"], "full length", grant["target"], grant["species"].casefold(), grant["sequence_sha256"],
          grant["sequence_sha256"], grant["msa_sha256"], list(range(1, grant["length"] + 1))))
    same(len(fields["sequence"]), grant["length"])
    construct = {**source, "sequence":fields["sequence"], "canonical_positions":positions,
                 "fasta_sha256":sha(files["protein.fasta"])}
    return package, files["protein.fasta"], raw_handoff, manifest, construct


def resolve_local(study, molecules, constructs, grant, manifest, incoming):
    fresh.require(study["target_accession"] == grant["target"]
                  and study["species"].casefold() == grant["species"].casefold(), "FRESH_SOURCE_LOCAL_TARGET")
    ligand = manifest["molecule"]
    matches = [m for m in molecules.values() if m["grade"] == "A" and m.get("role") == ligand["role"] == "PARENT"
               and all(m.get(k) == ligand[k] for k in ("full_inchikey", "identity_hash", "smiles"))]
    fresh.require(len(matches) == 1 and matches[0]["id"] == grant["molecule_id"]
                  and matches[0]["full_inchikey"] == grant["full_inchikey"], "FRESH_SOURCE_LOCAL_PARENT")
    related = [item for item in constructs if item["accession"] == incoming["accession"]
               and item["sequence_sha256"] == incoming["sequence_sha256"] and item["type"] == incoming["type"]]
    if related:
        fresh.require(len(related) == 1 and related[0]["species"].casefold() == incoming["species"].casefold()
                      and all(related[0].get(k) == incoming[k] for k in ("sequence", "canonical_positions")),
                      "FRESH_SOURCE_LOCAL_CONSTRUCT_AMBIGUOUS")
    return matches[0], related[0] if related else None


def original_registration(proposed, stored):
    # A renewal can change the current grant's digest. The immutable row retains its first authorization.
    existing = stored.get("external_origin")
    fresh.require(isinstance(existing, dict) and fresh.SHA.fullmatch(existing.get("source_grant_sha256") or "")
                  and {k:v for k,v in existing.items() if k != "source_grant_sha256"} == proposed,
                  "FRESH_SOURCE_REGISTRATION_CONFLICT")
    return existing["source_grant_sha256"]


def admit(conn, rid):
    grant = fresh.current(conn, rid)
    fresh.require(grant and grant["phase"] == "INPUT_ONLY" and grant.get("external_source"),
                  "FRESH_EXTERNAL_SOURCE_NOT_AUTHORIZED")
    package, fasta, raw_handoff, manifest, incoming = reviewed_source(grant)
    handoff = strict_json(raw_handoff)
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("reviewed-source:" + str(rid),))
    study, molecules, constructs = m2_packages.available(conn, rid)
    molecule, local = resolve_local(study, molecules, constructs, grant, manifest, incoming)
    if not local:
        key = digest(incoming)
        reserve(conn, rid, "prediction_input_construct", key, {"construct":1},
                context={"sequence_sha256":incoming["sequence_sha256"]})
        put_blob(fasta)
        local = ticket(conn, rid, m2_historical_assets.CONSTRUCT, key, incoming)[0]
    origin = {"research_id":manifest["research_id"], "molecule_id":manifest["molecule"]["id"],
              "construct_id":handoff["registered_construct_id"], "package_id":handoff["package_id"],
              "handoff_sha256":put_blob(raw_handoff), "operator_source":grant["external_source"]}
    archive = put_blob(package)
    row, _ = ticket(conn, rid, m2_packages.PACKAGE, archive, {
        "package_sha256":archive, "contract":manifest["schema"], "construct_id":local["id"], "molecule_id":molecule["id"],
        "input_yaml_sha256":manifest["member_hashes"]["input.yaml"], "protocol":"STANDARD", "seed":manifest["seed"],
        "guidance":manifest["guidance"]["mode"], "qualification":manifest["qualification"], "limits":manifest["limits"],
        "warnings":manifest["scientific_warnings"], "potentials":True, "specification_version":2,
        "gpu_execution":manifest["gpu_execution"], "external_origin":{**origin,"source_grant_sha256":grant["sha256"]}})
    first_grant = original_registration(origin, row)
    fresh.require(row["construct_id"] == local["id"]
                  and row["molecule_id"] == molecule["id"], "FRESH_SOURCE_REGISTRATION_CONFLICT")
    pin, _ = ticket(conn, rid, fresh.PACKAGE, fresh.pin_key(grant, False),
                    {"package_sha256":archive, "specification_sha256":handoff["specification_sha256"],
                     "construct_id":local["id"], "grant_sha256":grant["sha256"]})
    fresh.require(pin.get("grant_sha256") == first_grant and pin.get("construct_id") == local["id"]
                  and pin.get("package_sha256") == archive
                  and pin.get("specification_sha256") == handoff["specification_sha256"], "FRESH_SOURCE_PIN_CONFLICT")
    return row
