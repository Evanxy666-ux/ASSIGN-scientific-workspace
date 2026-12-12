"""Offline audio, scope and byte-range contracts of the showcase."""
from array import array
from hashlib import sha256
import math
from types import SimpleNamespace
import wave

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from scripts.synthesize_showcase_audio import synthesize
from skill_agent_phase1_2.backend.showcase import FILES, router, media_directory


@pytest.mark.parametrize("duration", [15, 75])
def test_audio(tmp_path, duration):
    path = tmp_path / "score.wav"
    synthesize(path, duration)
    with wave.open(str(path)) as f:
        assert (f.getframerate(), f.getnchannels(), f.getsampwidth(), f.getnframes()) == (48000, 2, 2, duration*48000)
        data = array("h", f.readframes(f.getnframes()))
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
        assert "attachment" in r.headers["content-disposition"]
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
    for kind in ["video","plate"]:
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
