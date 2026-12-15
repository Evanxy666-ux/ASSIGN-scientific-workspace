"""Derive registered protein windows and gate cross-object contact comparisons."""
import re

from ..scientific.contracts import digest
from ..scientific.m2_prediction_package import AMINO, fingerprint
from .cpu_research import ticket
from .m2_packages import CustomConstruct
from .m2_historical_assets import CONSTRUCT


def construct_window(accession, canonical, start, end):
    if not re.fullmatch(r"[A-Z0-9-]{1,30}", accession) or not AMINO.fullmatch(canonical):
        raise ValueError("M3_CANONICAL_SEQUENCE_REQUIRED")
    if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(canonical):
        raise ValueError("M3_INVALID_CANONICAL_WINDOW")
    sequence = canonical[start - 1:end]
    mapping = list(range(start, end + 1))
    fasta = f">{accession}\n{sequence}\n"
    custom = CustomConstruct(fasta=fasta, type="continuous region", canonical_positions=mapping)
    record = {
        "accession": accession,
        "canonical_start": start,
        "canonical_end": end,
        "canonical_reference_sha256": fingerprint(canonical.encode("ascii")),
        "sequence": sequence,
        "sequence_sha256": fingerprint(sequence.encode("ascii")),
        "fasta_sha256": fingerprint(fasta.encode("ascii")),
        "canonical_positions": mapping,
        "mapping_sha256": digest(mapping),
        "length": len(sequence),
        "warnings": [] if len(sequence) <= 1200 else ["M3_WINDOW_GPU_MEMORY_WARNING"],
        "type": custom.type,
    }
    return custom, record


def register_window(conn, study, canonical, start, end):
    if (canonical["accession"] != study["target_accession"]) != (canonical.get("construct_role") == "OFF_TARGET"):
        raise ValueError("M3_CANONICAL_TARGET_MISMATCH")
    if canonical.get("construct_role") == "OFF_TARGET" and not 200 <= end-start+1 <= 750:
        raise ValueError("M3_CONTIGUOUS_DOMAIN_REQUIRED")
    custom, doc = construct_window(canonical["accession"], canonical["sequence"], start, end)
    doc.update(construct_role=canonical.get("construct_role","PRIMARY_TARGET"),gene_symbol=canonical.get("gene_symbol"))
    doc["species"] = study["species"]
    return custom, ticket(conn, study["id"], CONSTRUCT, digest(doc), doc)[0]


def comparable_positions(left, right):
    """Compare only explicitly authored, study- and sequence-bound observations."""
    for field in ("study_id", "target_accession", "canonical_reference_sha256"):
        if not left.get(field) or left.get(field) != right.get(field):
            raise ValueError("M3_INCOMPATIBLE_" + field.upper())
    for record in (left, right):
        if (
            not record.get("identity_hash") or not record.get("protocol")
            or not record.get("construct_start") or not record.get("construct_end")
            or not record.get("evaluable_positions")
        ):
            raise ValueError("M3_COMPARISON_PROVENANCE_REQUIRED")
        if any(type(n) is not int or not record["construct_start"] <= n <= record["construct_end"]
               for n in record["evaluable_positions"]):
            raise ValueError("M3_INVALID_EVALUABLE_POSITIONS")
    common = set(left["evaluable_positions"]) & set(right["evaluable_positions"])
    if not common:
        raise ValueError("M3_NO_COMMON_EVALUABLE_CANONICAL_POSITIONS")
    return sorted(common)
