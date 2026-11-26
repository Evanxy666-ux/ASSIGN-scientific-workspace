"""Bounded raw CSV and structured NPY comparison from ASSIGN's verified MSA replay."""
import ast
import csv
import io
import struct
import zipfile
from pathlib import Path
MAX_MEMBER_BYTES = 12 * 1024 * 1024
DESCRIPTORS = {
    "sequences": [("seq_idx", "<i2"), ("taxonomy", "<i4"), ("res_start", "<i4"), ("res_end", "<i4"), ("del_start", "<i4"), ("del_end", "<i4")],
    "deletions": [("res_idx", "<i2"), ("deletion", "<i2")], "residues": [("res_type", "|i1")],
}
FORMATS = {"sequences": "<hiiiii", "deletions": "<hh", "residues": "b"}
TOKEN_LETTERS = "?-ARNDCQEGHILKMFPSTWYVX"
TOKEN_IDS = {letter: i for i, letter in enumerate(TOKEN_LETTERS) if letter != "?"}
TOKEN_IDS.update({letter: 22 for letter in "J B Z O U".split()})


def _need(condition, reason):
    if not condition:
        raise ValueError("D2_PROCESSED_MSA_INVALID")


def _read_processed(path):
    """A narrow structured-NPY reader. No pickle, extraction or dtype execution."""
    out = {}
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        _need(len(members) == 3 and {m.filename for m in members} == {k + ".npy" for k in DESCRIPTORS}, "MSA NPZ schema differs")
        _need(sum(m.file_size for m in members) <= MAX_MEMBER_BYTES, "MSA NPZ exceeds bounded size")
        for member in members:
            _need(not member.flag_bits & 1 and member.file_size <= MAX_MEMBER_BYTES, "Encrypted or oversized MSA member")
            data = archive.read(member.filename)
            _need(data[:6] == b"\x93NUMPY" and data[6:8] in (b"\x01\x00", b"\x02\x00"), "Unsupported MSA NPY version")
            width = 2 if data[6] == 1 else 4
            offset = 8 + width
            size = int.from_bytes(data[8:offset], "little")
            _need(0 < size <= 8192 and offset + size <= len(data), "Invalid MSA NPY header")
            header = ast.literal_eval(data[offset:offset + size].decode("latin1"))
            name = member.filename[:-4]
            _need(header.get("descr") == DESCRIPTORS[name] and header.get("fortran_order") is False, "MSA dtype differs or permits object payload")
            shape = header.get("shape")
            _need(isinstance(shape, tuple) and len(shape) == 1 and type(shape[0]) is int and shape[0] >= 0, "MSA shape is invalid")
            payload = data[offset + size:]
            _need(len(payload) == shape[0] * struct.calcsize(FORMATS[name]), "MSA NPY shape/byte mismatch")
            out[name] = payload if name == "residues" else tuple(struct.iter_unpack(FORMATS[name], payload))
    return out


def _parse_raw(path, cap):
    records, residue_bytes, deletions, visited = [], bytearray(), [], set()
    raw_count = 0
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        _need(reader.fieldnames == ["key", "sequence"], "Raw MSA columns differ")
        for row in reader:
            raw_count += 1
            _need(None not in row and row["sequence"] is not None, "Malformed raw MSA row")
            if len(records) >= cap:
                continue
            line = row["sequence"].strip()
            if not line:
                continue
            unique = line.replace("-", "").upper()
            if unique in visited:
                continue
            visited.add(unique)
            key = row["key"]
            try:
                taxonomy = -1 if key in ("", "nan", "NaN") else int(key)
            except (TypeError, ValueError):
                raise ValueError("D2_INVALID_MSA_TAXONOMY") from None
            residue, deletion, count = bytearray(), [], 0
            for char in line:
                if char != "-" and char.islower():
                    count += 1
                    continue
                _need(char in TOKEN_IDS, "Unregistered MSA residue token")
                if count:
                    _need(count <= 32767, "MSA deletion counter exceeds frozen dtype")
                    deletion.append((len(residue), count))
                    count = 0
                residue.append(TOKEN_IDS[char])
            # The source parser drops trailing insertions; do not invent a tail.
            records.append((len(records), taxonomy, len(residue_bytes), len(residue_bytes) + len(residue), len(deletions), len(deletions) + len(deletion)))
            residue_bytes.extend(residue)
            deletions.extend(deletion)
    return {"sequences": tuple(records), "residues": bytes(residue_bytes), "deletions": tuple(deletions)}, raw_count


def _aligned(processed, query):
    sequences, deletions = [], []
    last_res, last_del = 0, 0
    for index, row in enumerate(processed["sequences"]):
        seq_idx, taxonomy, start, end, ds, de = row
        _need(seq_idx == index and start == last_res and ds == last_del and end - start == len(query) and 0 <= ds <= de <= len(processed["deletions"]), "Processed MSA offsets/query length differ")
        tokens = processed["residues"][start:end]
        _need(len(tokens) == len(query) and all(1 <= t <= 22 for t in tokens), "Processed MSA has padding or unknown token encoding")
        sequences.append("".join(TOKEN_LETTERS[t] for t in tokens))
        deletion = [0] * len(query)
        used = set()
        for residue, count in processed["deletions"][ds:de]:
            _need(0 <= residue < len(query) and count > 0 and residue not in used, "Processed MSA deletion position/count invalid")
            deletion[residue] = count
            used.add(residue)
        deletions.append(deletion)
        last_res, last_del = end, de
    _need(last_res == len(processed["residues"]) and last_del == len(processed["deletions"]), "Processed MSA contains unreferenced data")
    _need(bool(sequences) and sequences[0] == query, "Processed query differs from approved construct")
    return sequences, deletions


def verify(raw, processed, sequence):
    from hashlib import sha256
    from tempfile import TemporaryDirectory
    if len(processed)>3_000_000 or len(raw)>8_000_000:
        raise ValueError("D2_MSA_BUDGET_EXCEEDED")
    with TemporaryDirectory(prefix="d2-msa-") as tmp:
        csv_path=Path(tmp)/"input.csv"
        csv_path.write_bytes(raw)
        parsed,n=_parse_raw(csv_path,8192)
    try:
        expected=_read_processed(io.BytesIO(processed))
    except (zipfile.BadZipFile,ValueError,KeyError,TypeError,SyntaxError,struct.error) as exc:
        raise ValueError("D2_PROCESSED_MSA_INVALID") from exc
    if parsed!=expected or not parsed["sequences"]:
        raise ValueError("D2_PROCESSED_MSA_CONTENT_CONFLICT")
    first=parsed["sequences"][0]
    query=bytes(parsed["residues"][first[2]:first[3]])
    if query!=bytes(TOKEN_IDS[c] for c in sequence):
        raise ValueError("D2_MSA_QUERY_MISMATCH")
    from .contracts import digest
    aligned,deletions=_aligned(parsed,sequence)
    seq_sha=digest(aligned)
    del_sha=digest(deletions)
    return {"parsed_sequences_sha256":seq_sha,"loaded_sequences_sha256":seq_sha,
            "parsed_deletions_sha256":del_sha,"loaded_deletions_sha256":del_sha,
            "parser_version":"boltz-2.2.1/csv.py:1dcabcac95b69e37336a112bf237ddfe8fb3c4b68d4a0277608a02f6cac8aa9c",
            "raw_relative_path":"04_inputs/frozen_msa/target_raw.csv","source_csv_sha256":sha256(raw).hexdigest(),"processed_reference_sha256":sha256(processed).hexdigest(),
            "query_sequence_sha256":sha256(sequence.encode()).hexdigest(),"raw_records":n,
            "matched_rows":len(expected["sequences"]),"matched_residues":len(expected["residues"]),
            "deletion_entries":len(expected["deletions"]),"parser_cap":8192,
            "verification":"EXACT_PARSED_ARRAY_MATCH","live_model_tensor_observation":False}
