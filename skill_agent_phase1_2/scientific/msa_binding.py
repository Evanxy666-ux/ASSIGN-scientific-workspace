"""Explicit MSA stage binding; raw, parsed and model tensors remain distinct."""
from .contracts import ScientificError, digest, is_sha256, sequence_hash


def bind_msa(*, query_sequence, raw_sha256, parsed_sequences, deletion_rows, parser_cap=8192,
             parser_version, consumer_path, loaded_sequence_sha256, loaded_deletions_sha256,
             tensor_sha256=None, raw_record_count=None, remote_generation=False):
    def fail(message):
        raise ScientificError("MSA_FAILURE", message)
    if parser_cap != 8192 or remote_generation:
        fail("Frozen D2 requires cap 8192 and explicit local MSA")
    if not is_sha256(raw_sha256) or not parser_version or not consumer_path:
        fail("MSA source/parser/consumer binding incomplete")
    if not parsed_sequences or len(parsed_sequences) > parser_cap or parsed_sequences[0] != query_sequence:
        fail("Parsed MSA query or cap mismatch")
    if len(parsed_sequences) != len(deletion_rows):
        fail("MSA sequence/deletion row count mismatch")
    for sequence, deletion in zip(parsed_sequences, deletion_rows):
        if len(sequence) != len(query_sequence) or len(deletion) != len(sequence):
            fail("MSA aligned column/deletion length mismatch")
        if any(type(x) is not int or x < 0 for x in deletion):
            fail("Invalid MSA deletion record")
    seq_sha, del_sha = digest(parsed_sequences), digest(deletion_rows)
    if seq_sha != loaded_sequence_sha256 or del_sha != loaded_deletions_sha256:
        fail("Parsed and loaded MSA content differ")
    if raw_record_count is not None and (raw_record_count < len(parsed_sequences) or raw_record_count < 1):
        fail("Raw MSA record count inconsistent")
    if tensor_sha256 is not None and not is_sha256(tensor_sha256):
        fail("Invalid model tensor hash")
    return {"status": "BOUND", "query_sequence_sha256": sequence_hash(query_sequence), "raw_sha256": raw_sha256,
            "parser_cap": parser_cap, "parser_version": parser_version, "consumer_path": consumer_path,
            "raw_record_count": raw_record_count, "parsed_record_count": len(parsed_sequences), "parsed_sequences_sha256": seq_sha,
            "parsed_deletions_sha256": del_sha, "loaded_sequences_sha256": loaded_sequence_sha256,
            "loaded_deletions_sha256": loaded_deletions_sha256, "tensor_sha256": tensor_sha256,
            "tensor_status": "BOUND" if tensor_sha256 else "NOT_YET_GENERATED", "remote_generation_allowed": False}


def validate_msa_binding(binding, query_sequence_sha256, expected=None):
    required = ("raw_sha256", "query_sequence_sha256", "parsed_sequences_sha256", "parsed_deletions_sha256", "loaded_sequences_sha256", "loaded_deletions_sha256")
    if any(not is_sha256(binding.get(k)) for k in required):
        raise ScientificError("MSA_FAILURE", "MSA manifest lacks required stage hashes")
    if binding.get("parser_cap") != 8192 or binding.get("remote_generation_allowed") is not False:
        raise ScientificError("MSA_FAILURE", "MSA cap/generation policy mismatch")
    if binding["query_sequence_sha256"] != query_sequence_sha256 or binding["parsed_sequences_sha256"] != binding["loaded_sequences_sha256"] or binding["parsed_deletions_sha256"] != binding["loaded_deletions_sha256"]:
        raise ScientificError("MSA_FAILURE", "MSA query/content roundtrip mismatch")
    if not binding.get("parser_version") or not binding.get("consumer_path"):
        raise ScientificError("MSA_FAILURE", "MSA parser consumer is unbound")
    if expected:
        different = [k for k, v in expected.items() if binding.get(k) != v]
        if different:
            raise ScientificError("MSA_FAILURE", "MSA differs from approved binding", fields=different)
    return {"status": "PASS", "scope": "BOUND_STAGES_ONLY", "tensor_status": binding.get("tensor_status", "NOT_YET_GENERATED")}
