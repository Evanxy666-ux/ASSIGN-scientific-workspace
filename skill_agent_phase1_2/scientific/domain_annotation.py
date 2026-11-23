"""Local UniProt flat-file reader; no network and no inferred domain boundaries."""
import re
from pathlib import Path
from .contracts import DomainAnnotationSet, ScientificError, file_hash, sequence_hash


def load_uniprot(path: str | Path) -> DomainAnnotationSet:
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig")
    accession = re.search(r"^AC\s+(\w+);", text, re.M)
    seq_header = re.search(r"^SQ\s+SEQUENCE\s+(\d+) AA;", text, re.M)
    if accession is None or seq_header is None or "\n//" not in text:
        raise ScientificError("INPUT_SCHEMA_ERROR", "Incomplete UniProt record")
    sequence = "".join(re.findall(r"[A-Z]+", text[seq_header.end():].split("\n", 1)[1].split("//", 1)[0]))
    if len(sequence) != int(seq_header.group(1)) or not re.fullmatch(r"[ACDEFGHIKLMNPQRSTVWYXBZUO]+", sequence):
        raise ScientificError("INPUT_SCHEMA_ERROR", "UniProt sequence length or alphabet mismatch")
    source_sha = file_hash(path)
    features, current, conflicts = [], None, []
    for line in text.splitlines():
        match = re.match(r"^FT   (\w+)\s+(\S+)", line)
        if match:
            current = None
            kind, location = match.groups()
            if kind not in {"DOMAIN", "TRANSMEM", "TOPO_DOM", "DISULFID"}:
                continue
            bounds = re.fullmatch(r"(\d+)\.\.(\d+)", location)
            if bounds is None:
                conflicts.append({"feature": kind, "location": location, "reason": "UNCERTAIN_BOUNDARY"})
                continue
            start, end = map(int, bounds.groups())
            if not 1 <= start <= end <= len(sequence):
                raise ScientificError("INPUT_SCHEMA_ERROR", "UniProt feature outside sequence", location=location)
            current = {"kind": kind, "start": start, "end": end, "name": "", "sequence": sequence[start-1:end], "evidence_level": "REVIEWED_SEQUENCE_ANNOTATION", "source_sha256": source_sha}
            features.append(current)
        elif current and '/note="' in line:
            current["name"] = line.split('/note="', 1)[1].rstrip('"')
    seq_ver = re.search(r"sequence version (\d+)\.", text)
    entry_ver = re.search(r"entry version (\d+)\.", text)
    return DomainAnnotationSet(accession.group(1), "canonical", sequence, sequence_hash(sequence),
                               seq_ver.group(1) if seq_ver else "UNKNOWN", entry_ver.group(1) if entry_ver else "UNKNOWN",
                               source_sha, str(path.resolve()), tuple(f for f in features if f["kind"] == "DOMAIN"),
                               tuple(f for f in features if f["kind"] != "DOMAIN"), tuple(conflicts))
