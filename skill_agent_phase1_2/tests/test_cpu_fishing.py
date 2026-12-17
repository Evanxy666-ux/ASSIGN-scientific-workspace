"""Synthetic chemistry and ordinary-session file handoff tests. No external search."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from skill_agent_phase1_2.backend.cpu_fishing import binding, conformer
from skill_agent_phase1_2.backend.cpu_research import chemistry
from skill_agent_phase1_2.scientific.fishing_importer import parse_discovery_csv


EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
DEMO = (EXAMPLES / "target_fishing_demo.csv").read_bytes()
HASH = "f" * 64
KEY = "LFQSCWFLJHTTHZ-UHFFFAOYSA-N"
MANIFEST = {"sdf_sha256": HASH, "full_inchikey": KEY}


def test_binding_requires_complete_correlating_evidence():
    records = parse_discovery_csv(DEMO)["records"]
    assert all(row["target_accession_hint"] is None for row in records)
    h = hashlib.sha256(DEMO).hexdigest()
    assert binding(records,None,MANIFEST,h)[0] == "UNKNOWN"
    rcpt = f"query_sdf_sha256,query_inchikey,result_sha256\n{HASH},{KEY},{h}\n".encode()
    assert binding(records,rcpt,MANIFEST,h) == ("MATCHED_USER_SUPPLIED", [])
    assert binding(records,rcpt,MANIFEST,"0"*64)[0] == "CONFLICT"
    assert binding(records,b"bad,columns\n1,2",MANIFEST,h)[0] == "UNKNOWN"
    records[0]["raw_record"].update(query_sdf_sha256="bad")
    assert binding(records,rcpt,MANIFEST,h)[0] == "CONFLICT"


def test_frozen_parent_sdf_with_real_rdkit():
    if not os.getenv("ASSIGN_RDKIT_PYTHON"):
        pytest.skip("Requires a configured local RDKit CPU environment")
    smiles = ["CCO","C[C@H](O)F","C/C=C/C","c1ccccc1","CC(O)F"]
    profiles = chemistry({"op":"profiles","smiles":smiles})["profiles"]
    assert profiles[smiles[-1]]["error"] == "UNDEFINED_STEREO"
    for s in smiles[:-1]:
        ident = profiles[s]["identity"]
        parent = {"smiles":s, "identity_hash":ident["identity_hash"], "identity":ident}
        hid = uuid4()
        receipt = conformer(parent, hid)
        assert receipt["geometric_stereochemistry"] == "MATCHED"
        assert receipt["full_inchikey"] == ident["full_inchikey"]
        assert conformer(parent,hid)["sdf_sha256"] == receipt["sdf_sha256"]
        assert conformer(parent,uuid4())["sdf_sha256"] != receipt["sdf_sha256"]


def test_loopback_handoff_with_disposable_studies():
    # Explicit isolated development port only. Never fall back to the production service.
    port = os.getenv("ASSIGN_FISHING_QA_WEB_PORT")
    if not port:
        pytest.skip("Needs an explicitly started isolated local CPU development web server")
    assert port.isdecimal() and 20000 <= int(port) <= 65535
    origin = f"http://127.0.0.1:{port}"
    api_port = os.getenv("ASSIGN_FISHING_QA_API_PORT",port)
    assert api_port.isdecimal() and 20000 <= int(api_port) <= 65535
    with httpx.Client(base_url=f"http://127.0.0.1:{api_port}", timeout=100,
                      trust_env=False, follow_redirects=False) as client:
        health = client.get("/api/v1/health/local-review").raise_for_status().json()
        assert health["mode"] == "local-review" and health["status"] == "READY"
        csrf = client.get("/api/v1/session").raise_for_status().json()["csrf"]
        def post(path, data, expected=200, key=None):
            resp = client.post("/api/v1/researches"+path, json=data, headers={
                "x-csrf-token":csrf, "origin":origin, "idempotency-key":key or uuid4().hex})
            assert resp.status_code == expected, (expected,resp.status_code,resp.text[:280])
            return resp.json()
        def get(path):
            return client.get("/api/v1/researches"+path)
        def create():
            return post("", {"name":"Synthetic fishing QA "+uuid4().hex,"target_accession":"QA-CPU"})["id"]
        study, other = create(), create()
        prefix = f"/{study}/cpu"
        second = f"/{other}/cpu"
        b64 = lambda b: base64.b64encode(b).decode("ascii")
        raw_source = (EXAMPLES / "screening_demo.csv").read_bytes()
        src = post(prefix+"/sources", {"filename":"synthetic.csv","kind":"CSV","content_base64":b64(raw_source)})
        v = post(prefix+"/screenings", {"source_id":src["id"],"threshold":"-4.5"})
        req = {"version_id":v["id"], "identity_hash":v["candidates"][0]["identity_hash"]}
        handoffs = prefix+"/fishing/handoffs"
        post(handoffs,req,409)
        post(prefix+"/selection",req)
        post(second+"/fishing/handoffs",req,404)
        key = uuid4().hex
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(post,handoffs,req,key=key)
            second_click = pool.submit(post,handoffs,req)
            h = first.result()
            assert second_click.result()["id"] == h["id"]
        assert post(handoffs,req,key=key)["id"] == h["id"]
        assert len(get(handoffs).json()["items"]) == 1
        hp = handoffs+"/"+h["id"]
        sdf = get(hp+"/sdf").raise_for_status().content
        assert hashlib.sha256(sdf).hexdigest() == h["sdf_sha256"]
        assert hashlib.sha256(get(hp+"/manifest").raise_for_status().content).hexdigest() == h["manifest_sha256"]
        assert get(second+"/fishing/handoffs/"+h["id"]+"/sdf").status_code == 404
        def submit(raw, kind, receipt=None):
            doc = {"filename":"synthetic-return.csv","content_base64":b64(raw),"source_kind":kind}
            if receipt is not None:
                doc["receipt_base64"] = b64(receipt)
            return post(hp+"/returns",doc)
        unknown = submit(DEMO,"SIMULATED")
        assert unknown["binding_status"] == "UNKNOWN" and unknown["provenance"] == "SIMULATED"
        assert submit(DEMO,"SIMULATED")["id"] == unknown["id"]
        assert get(hp+"/returns/"+unknown["id"]+"/source").raise_for_status().content == DEMO
        assert get(handoffs).json()["items"][0]["state"] == "WAITING_EXTERNAL_DRUGCLIP_RESULT"
        # Synthetic control exercising the user-supplied import path (no remote service ran).
        raw_hash = hashlib.sha256(DEMO).hexdigest()
        receipt = f"query_sdf_sha256,query_inchikey,result_sha256\n{h['sdf_sha256']},{h['full_inchikey']},{raw_hash}\n".encode()
        conflict = submit(DEMO,"USER_SUPPLIED",receipt.replace(raw_hash.encode(),b"0"*64))
        assert conflict["binding_status"] == "CONFLICT"
        unproven = submit(DEMO,"USER_SUPPLIED")
        assert unproven["binding_status"] == "UNKNOWN"
        matched = submit(DEMO,"USER_SUPPLIED",receipt)
        assert matched["binding_status"] == "MATCHED_USER_SUPPLIED" and matched["provider_attestation"] == "NOT_VERIFIED"
        assert matched["row_count"] == 2 and matched["records"][0]["source_ordinal"] == 1
        different = DEMO.replace(b"0.72",b"0.71")
        replacement = receipt.replace(raw_hash.encode(),hashlib.sha256(different).hexdigest().encode())
        assert submit(different,"USER_SUPPLIED",replacement)["binding_status"] == "CONFLICT"
        history = get(handoffs).raise_for_status().json()["items"][0]
        assert history["state"] == "RESULT_IMPORTED" and len(history["returns"]) == 5
        assert get(second+"/fishing/handoffs").raise_for_status().json()["items"] == []
