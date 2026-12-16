"""Offline audio, scope and byte-range contracts of the showcase."""
from array import array
from hashlib import sha256
import math
from types import SimpleNamespace
import wave
from time import perf_counter
from scripts.showcase_dsp import measure
from scripts.showcase_integrity import beat_grid_jumps, verify_sources

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from scripts.synthesize_showcase_audio import synthesize
from skill_agent_phase1_2.backend.showcase import FILES, SUBTITLES, router, media_directory


@pytest.fixture(scope="module")
def masters(tmp_path_factory):
    result = {}
    for duration in (15,75):
        path = tmp_path_factory.mktemp("score")/"score.wav"
        start = perf_counter()
        synthesize(path, duration)
        assert perf_counter()-start < 15
        with wave.open(str(path)) as f:
            assert (f.getframerate(),f.getnchannels(),f.getsampwidth(),f.getnframes()) == (48000,2,2,duration*48000)
            result[duration] = f.readframes(f.getnframes())
    return result


@pytest.mark.parametrize("duration", [15, 75])
def test_audio(masters, duration):
    stats = measure(masters[duration], duration)
    assert stats["harmonic_overtone_energy_ratio"] >= .22
    assert .08 <= stats["side_to_mid_energy_ratio"] <= .8
    assert -19.5 <= stats["rms_dbfs"] <= -13 and stats["peak_dbfs"] <= -1
    if duration == 75:
        assert stats["section_range_db"] >= 2
        for v in [stats["section_rms_db"], stats["brightness_1500_4000"]]:
            assert min(v[3:5]) > max(v[0], v[6])
    data = array("h",masters[duration])
    assert data[0] == data[-1] == 0 and data[::2] != data[1::2]
    assert 20*math.log10(max(map(abs, data))/32768) < -.5
    assert -24 < 10*math.log10(sum(x*x for x in data)/len(data)/32768**2) < -12
    for i in range(0, len(data), 96000):
        assert max(data[i:i+96000]) > 120


def client(root):
    app = FastAPI()
    app.include_router(router(root))
    return TestClient(app, base_url="http://testserver/api/v1/showcase/")


def test_files_and_seek(tmp_path):
    c = client(tmp_path)
    assert c.get("status").json()["videos"]["intro"] is False
    assert c.get("video/intro").status_code == 404
    contents = bytes(range(256))*24
    for key, filename in FILES.items():
        (tmp_path / filename).write_bytes(contents)
        r = c.get("video/"+key)
        assert r.status_code == 200 and r.content == contents
        assert r.headers["content-type"] == ("image/png" if key == "poster" else "video/mp4")
        assert r.headers["x-content-sha256"] == sha256(contents).hexdigest()
        assert r.headers["content-disposition"].startswith("inline")
        assert c.head("video/"+key+"?download=1").headers["content-disposition"].startswith("attachment")
        for flag in ("0","yes","true","01"):
            assert c.get("video/"+key+"?download="+flag).headers["content-disposition"].startswith("inline")
        assert c.head("video/"+key,headers={"Range":"bytes=0-1"}).status_code==206
        s = c.get("video/"+key, headers={"Range":"bytes=7-32"})
        assert s.status_code == 206 and s.content == contents[7:33]
        assert s.headers["x-content-sha256"] == r.headers["x-content-sha256"]
        assert c.get("video/"+key, headers={"Range":"bytes=99999-"}).status_code == 416
    (tmp_path/"plates").mkdir()
    (tmp_path/"plates/reports.png").write_bytes(contents)
    assert c.get("plate/reports").content == contents
    assert c.get("plate/reports.png").headers["x-content-sha256"] == sha256(contents).hexdigest()
    assert c.get("status").json()["plates"] == ["reports"]
    assert c.post("video/full").status_code == 405


@pytest.mark.parametrize("bad", ["private", "%2e%2e", "..%2fsecret", "%5c..%5csecret", "secret.png", "full.mp4"])
def test_unknown_paths(tmp_path, bad):
    (tmp_path/"secret.png").write_bytes(b"fixture")
    for kind in ["video","plate","audio","subtitles"]:
        assert client(tmp_path).get(kind+"/"+bad).status_code in (400,404)


def test_isolation(tmp_path):
    def root(web,api):
        return media_directory(SimpleNamespace(origin=f"http://127.0.0.1:{web}", api_host=f"127.0.0.1:{api}"))
    assert root(46770,46771) != root(20770,20771)
    assert root(46770,20771) is None
    assert client(None).get("status").json()["plates"] == []
    target = tmp_path/"unrelated"
    target.write_bytes(b"fixture")
    (tmp_path/FILES["intro"]).hardlink_to(target)
    assert client(tmp_path).get("video/intro").status_code == 404


def test_plate_bound_measurements(tmp_path):
    import json
    from skill_agent_phase1_2.backend.showcase import PLATES
    c = client(tmp_path)
    assert c.get("status").json()["facts"] is None
    (tmp_path/"plates").mkdir()
    doc = dict(plates={}, facts=dict(parent="89380218", child="89380218-R1", lead="PPTN", reference="9J0B",
        rows=14, unique=13, endpoints=41, columns=18, appendix=44, ic50="270.1", jaccard="0.53571", plip="16",
        retention=None, childPlip=None, polished=True, rule=True, figures=[1,3,4], other="untrusted"))
    for name in PLATES:
        data = name.encode()
        (tmp_path/"plates"/(name+".png")).write_bytes(data)
        doc["plates"][name] = dict(sha256=sha256(data).hexdigest())
    (tmp_path/"capture.json").write_text(json.dumps(doc))
    facts = c.get("status").json()["facts"]
    assert facts["plip"] == "16" and "other" not in facts and not facts["polished"]
    for figures, valid in [(list(range(1,8)),True),([1,2,3,4,5,6],False),([True,3,4],False)]:
        doc["facts"]["figures"]=figures
        (tmp_path/"capture.json").write_text(json.dumps(doc))
        assert bool(c.get("status").json()["facts"]) is valid
    doc["facts"]["figures"]=list(range(1,8))
    (tmp_path/"capture.json").write_text(json.dumps(doc))
    (tmp_path/"plates/pose.png").write_bytes(b"another snapshot")
    assert c.get("status").json()["facts"] is None


def test_audio_route(tmp_path):
    from skill_agent_phase1_2.backend.showcase import AUDIOS
    c = client(tmp_path)
    assert c.get("status").json()["audios"] == {"intro": False, "full": False, "bgm": False}
    for kind, name in AUDIOS.items():
        uri = "audio/"+kind
        assert c.get(uri).status_code == 404
        data = bytes(range(256))*20
        (tmp_path/name).write_bytes(data)
        assert c.get("status").json()["audios"][kind]
        for response in (c.get(uri), c.head(uri)):
            assert response.status_code == 200
            assert response.headers["content-type"] == "audio/mp4"
            assert response.headers["content-disposition"].startswith("inline")
            assert response.headers["accept-ranges"] == "bytes"
            assert response.headers["x-content-sha256"] == sha256(data).hexdigest()
        assert c.head(uri).content == b"" and c.get(uri).content == data
        partial = c.get(uri, headers={"Range":"bytes=67-70"})
        assert partial.status_code == 206 and partial.content == data[67:71]
        assert c.get(uri, headers={"Range":"bytes=5120-"}).status_code == 416
        assert c.post(uri).status_code == 405
        (tmp_path/kind).hardlink_to(tmp_path/name)
        assert c.head(uri).status_code == 404 and not c.get("status").json()["audios"][kind]


def test_distinct_cadences(masters):
    intro, full = masters[15], masters[75]
    assert intro[:9*192000] == full[:9*192000]
    assert intro[11*192000:] != full[11*192000:15*192000]
    for pcm in (intro,full):
        assert max(map(abs,array("h",pcm[-1920:]))) < 300
    assert max(map(abs,array("h",full[14*192000:15*192000]))) > 3000


def test_approved_smooth_score():
    verify_sources()


@pytest.mark.parametrize("seconds", [15, 75])
def test_zero_beat_grid_jumps(masters, seconds):
    pcm = masters[seconds]
    assert beat_grid_jumps(pcm) == 0
    # Inject the same single-sample step in either channel at exactly one beat.
    # The neighbouring frame, a sub-threshold click and normal high slopes do not count.
    for channel in (0, 1):
        signal = bytearray(31000*4)
        offset = 30000*4+channel*2
        for amplitude, expected in ((1150, 0), (1151, 1), (-3500, 1)):
            signal[offset:offset+2] = amplitude.to_bytes(2, "little", signed=True)
            assert beat_grid_jumps(signal) == expected
        signal[offset:offset+2] = bytes(2)
        signal[offset+16:offset+18] = (5000).to_bytes(2, "little", signed=True)
        assert beat_grid_jumps(signal) == 0
    assert beat_grid_jumps(b"\x00\x00\x00\x00\x00\x08\x00\x08"*15500) == 0


def test_showcase_public_links():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    release = "https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/"
    tag = "v0.8.2-structure-grounded-english-reviewer-showcase"
    url = release+"download/"+tag+"/"
    from skill_agent_phase1_2.backend.showcase import AUDIOS
    for path in ("README.md", "README_CN.md"):
        text = (root/path).read_text(encoding="utf8")
        assert "ASSIGN: Agent-aSsisted, Structure-Informed and reference-Guided computational screeNing of small molecules" in text
        assert "This private development branch" not in text
        assert f"]({url}{FILES['poster']})]({release}tag/{tag})" in text
        for name in [*FILES.values(), *AUDIOS.values(), *SUBTITLES.values(), "showcase_manifest.json"]:
            assert f"]({url}{name})" in text
        assert "Predicted IC50-like" in text and "WORKFLOW_FIXTURE" in text


def test_ducking_envelope_and_voice_boundaries():
    from scripts.mix_showcase_narration import ATTACK, RELEASE, envelope, script, pronounce, subtitles
    doc = script()
    assert (ATTACK, RELEASE) == (13440, 24960)
    spoken = " ".join(pronounce(doc, c) for c in doc["cues"])
    for word in ("assign", "P two Y fourteen R", "R D Kit", "Boltz two", "nine J zero I", "Sin Craft", "ad-met"):
        assert word in spoken
    assert all(-4 <= c["rate"] <= 6 for c in doc["cues"])
    for pause in ("six auditable steps", "38 design slots", "experimental validation"):
        assert pause in spoken
    last = 15*48000
    for c in doc["cues"]:
        s, e = round(c["start"]*48000), round(c["speechEnd"]*48000)
        assert last <= s-ATTACK < s < e <= c["end"]*48000
        assert envelope(s-ATTACK,s,e) == envelope(e+RELEASE,s,e) == 0
        assert envelope(s,s,e) == envelope(e,s,e) == 1
        assert envelope(s-ATTACK//2,s,e) == pytest.approx(.5)
        assert envelope(e+RELEASE//2,s,e) == pytest.approx(.5)
        assert envelope(s-1,s,e) > .999999 and envelope(e+1,s,e) > .999999
        last = e+RELEASE
    assert last <= 73.05*48000
    for lang in SUBTITLES:
        vtt = subtitles(doc["cues"],lang)
        assert vtt.startswith("WEBVTT\n\n") and vtt.count(" --> ") == 6
        assert all(c[lang] in vtt for c in doc["cues"])


@pytest.mark.parametrize("lang", ["zh","en"])
def test_subtitle_route(tmp_path, lang):
    c = client(tmp_path)
    key = "subtitles/"+lang
    assert not c.get("status").json()["subtitles"][lang]
    raw = "WEBVTT\n\n00:00:15.350 --> 00:00:23.540\n研究\n".encode()
    file = tmp_path/SUBTITLES[lang]
    file.write_bytes(raw)
    assert c.get("status").json()["subtitles"][lang]
    for response in [c.get(key), c.head(key)]:
        assert response.status_code == 200
        assert response.headers["content-type"] == "text/vtt; charset=utf-8"
        assert response.headers["content-disposition"].startswith("inline")
        assert response.headers["x-content-sha256"] == sha256(raw).hexdigest()
    assert c.head(key).content == b"" and c.get(key).content == raw
    assert c.get(key, headers={"Range":"bytes=0-2"}).content == b"WEB"
    assert c.post(key).status_code == 405
    assert c.get("subtitles/fr").status_code == 404
    (tmp_path/"alias").hardlink_to(file)
    assert c.head(key).status_code == 404


@pytest.mark.parametrize("bad_rate", [-5, 7, 52])
def test_documentary_rate_guard(tmp_path, monkeypatch, bad_rate):
    import json
    from scripts import mix_showcase_narration as mixer
    data = mixer.script()
    data["cues"][-1]["rate"] = bad_rate
    doc = tmp_path/"script.json"
    doc.write_text(json.dumps(data), encoding="utf8")
    monkeypatch.setattr(mixer, "DOC", doc)
    with pytest.raises(ValueError, match="documentary"):
        mixer.script()


def test_showcase_pipeline_counts_unique_export_evidence():
    from scripts.showcase_evidence import evidence_steps
    rows = [{"id":"screen"}]
    snapshot = dict(screens=rows, experimental_references=[{"pdb_entry":n} for n in ("A","B","B")],
                    groups=[{"seeds":[{"run_id":n} for n in (1,2,2,3)]}], fishing=[{"id":"return"}],
                    campaign={"items":[{"id":"a","admet":{"one":0}},{"id":"b","admet":None}]})
    reports = [{"id":n} for n in ("zh","en")]
    assert evidence_steps(snapshot, reports)==dict(screening=1,references=2,binding=3,fishing=1,design=1,reports=2)
    with pytest.raises(ValueError, match="Incomplete exported pipeline"):
        evidence_steps(dict(snapshot,groups=[]), reports)


def test_v082_delivery_scope():
    from pathlib import Path
    import ast
    import re
    from skill_agent_phase1_2.backend.showcase import AUDIOS

    root = Path(__file__).resolve().parents[2]
    names = [*FILES.values(), *SUBTITLES.values(), *AUDIOS.values()]
    assert len(set(names)) == 8
    assert all(n.startswith("ASSIGN_v0.8.2_") for n in names)
    path = root / "scripts/showcase_cinema.py"
    code = path.read_text("utf-8")
    assert not re.search(r"[\u3400-\u9fff\uf900-\ufaff]", code)
    literals = {node.targets[0].id: ast.literal_eval(node.value) for node in ast.parse(code).body
                if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in {"EDIT", "BADGES", "FLOW", "NOTES"}}
    shots = literals["EDIT"]
    assert len(shots) == 24 and len(literals["BADGES"]) == len(literals["NOTES"]) == 6
    assert [x[0] for x in shots if len(x)==2] == [0,7.5,24,34,46,67]
    assert [round((b-a)*60) for a,b in literals["FLOW"]] == [450,450,180,222,210,480]
    assert "PENDING VALIDATION" in literals["BADGES"][-1]
    assert "C4D (R)" in literals["NOTES"][2] and "(S) RETAINED" in literals["NOTES"][4]
    assert len({x[1] for x in shots}) == 24


def test_v082_capture_rejects_wrong_plate_language(tmp_path, monkeypatch):
    import json
    import sys
    from scripts import showcase_evidence as evidence
    from scripts.showcase_integrity import verify_capture

    monkeypatch.setitem(sys.modules,"showcase_evidence",evidence)
    (tmp_path/"plates").mkdir()
    rows = {}
    for n in range(24):
        data = str(n).encode()
        (tmp_path/"plates"/f"p{n}.png").write_bytes(data)
        rows[f"p{n}"] = dict(locale="en",cjk=0,sha256=sha256(data).hexdigest(),width=3840,height=2160)
    doc = dict(study=evidence.STUDY,sources=evidence.PINS,denied=0,plates=rows,facts=dict(figures=list(range(1,8))))
    def validate():
        (tmp_path/"capture.json").write_text(json.dumps(doc))
        verify_capture(tmp_path)
    validate()
    for lang,n in [("zh",0),("en",1)]:
        rows["p3"].update(locale=lang,cjk=n)
        with pytest.raises(ValueError,match="Plate integrity"):
            validate()
