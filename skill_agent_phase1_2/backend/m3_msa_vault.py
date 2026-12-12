"""Freeze one validated alignment per study, target and construct sequence."""
from ..scientific.contracts import digest
from ..scientific.m2_prediction_package import fingerprint, validate_msa
from .cpu_research import ticket
from .cpu_storage import get_blob, put_blob


KIND = "M3_FROZEN_WINDOW_MSA"


def identity(research_id, accession, sequence):
    return digest([str(research_id), accession, fingerprint(sequence.encode("ascii"))])


def frozen_record(conn, research_id, accession, sequence):
    key = identity(research_id, accession, sequence)
    row = conn.execute(
        "SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s",
        (research_id, KIND, key),
    ).fetchone()
    if not row:
        return None
    record = row["metadata"]
    raw = get_blob(record["msa_sha256"])
    if fingerprint(raw) != record["msa_sha256"] or validate_msa(raw, sequence) != record["format"]:
        raise ValueError("M3_FROZEN_MSA_DRIFT")
    return record, raw


def freeze(conn, research_id, accession, sequence, raw, source):
    if source not in {"USER_UPLOADED", "STAGE0_FREEZE_EXTERNAL", "STAGE0_FREEZE_LOCAL_MMSEQS"}:
        raise ValueError("M3_INVALID_MSA_SOURCE")
    key = identity(research_id, accession, sequence)
    if not 0 < len(raw) <= 16 * 1024**2:
        raise ValueError("PREDICTION_FILE_SIZE_LIMIT")
    extension = validate_msa(raw, sequence)
    msa_hash = put_blob(raw)
    record, _ = ticket(conn, research_id, KIND, key, {
        "target_accession": accession,
        "construct_sequence_sha256": fingerprint(sequence.encode("ascii")),
        "msa_sha256": msa_hash,
        "format": extension,
        "source": source,
    })
    if record["msa_sha256"] != msa_hash:
        raise ValueError("M3_MSA_ALREADY_FROZEN_FOR_WINDOW")
    return record
