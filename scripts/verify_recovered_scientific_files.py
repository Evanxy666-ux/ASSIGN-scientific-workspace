"""Validate frozen formal sci artifacts by source SHA using real file parsers."""
from pathlib import Path
import argparse, hashlib, json, math, re, shlex
from xml.etree import ElementTree as ET
from pypdf import PdfReader

def verify(base, manifest, science):
    data=json.loads(Path(manifest).read_text("utf8"));receipt=json.loads(Path(science).read_text("utf-8-sig"))
    def artifact(digest):
        if not re.fullmatch(r"[0-9a-f]{64}",digest):raise ValueError("invalid artifact digest")
        key="cpu-artifacts/"+digest[:2]+"/"+digest
        if data[key]["sha256"]!=digest:raise ValueError("registered source and archive differ")
        raw=(Path(base)/key).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=digest:raise ValueError("restored blob hash mismatch")
        return Path(base)/key
    out={}
    for language in ("zh","en"):
        item=receipt["files"][language+"/summary/pdf"];p=artifact(item["sha256"])
        with p.open("rb") as f:
            if f.read(5)!=b"%PDF-":raise ValueError("invalid PDF header")
            f.seek(0);pdf=PdfReader(f);body=" ".join(page.extract_text() or "" for page in pdf.pages)
            if not body.strip() or (language=="zh" and not re.search(r"[\u4e00-\u9fff]",body)):raise ValueError("PDF text extraction failed")
            out[language+"_pdf"]={"pages":len(pdf.pages),"text_characters":len(body),"sha256":item["sha256"]}
    xml_digest=receipt["native_xml_sha256"];xml=ET.parse(artifact(xml_digest)).getroot()
    if xml.tag!="report" or xml.find(".//bindingsite") is None:raise ValueError("PLIP structured report missing")
    out["plip_xml"]={"root":xml.tag,"binding_sites":len(xml.findall(".//bindingsite")),"sha256":xml_digest}
    # Pinned to the actual Stage 4 execution artifact and the verified production pose receipt.
    cif="0317340f43d1f7e36c47b4e3009da989b2384749607d2daabfc1cf636a334054"
    if receipt["pose"]!="e78a0b5b-9cf6-47e9-baa8-a38600d4d1bf":raise ValueError("unexpected native pose")
    lines=artifact(cif).read_text("utf8").splitlines();i=0;count=0
    while i<len(lines):
        if lines[i].strip()!="loop_":i+=1;continue
        i+=1;names=[]
        while i<len(lines) and lines[i].startswith("_"):names.append(lines[i].strip());i+=1
        xyz=["_atom_site.Cartn_"+k for k in "xyz"]
        if not all(k in names for k in xyz):continue
        indices=[names.index(x) for x in xyz]
        while i<len(lines):
            line=lines[i].strip()
            if not line or line.startswith("#") or line.startswith("_") or line=="loop_":break
            row=shlex.split(line,posix=False)
            if len(row)!=len(names) or not all(math.isfinite(float(row[k])) for k in indices):raise ValueError("invalid atom-site coordinates")
            count+=1;i+=1
        break
    if count==0:raise ValueError("no native CIF atom-site coordinates")
    out["cif"]={"sha256":cif,"atom_site_coordinates":count,"pose":receipt["pose"]}
    return out

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("artifacts","manifest","science_receipt"):p.add_argument(name,type=Path)
    a=p.parse_args();print(json.dumps(verify(a.artifacts,a.manifest,a.science_receipt),ensure_ascii=True))
