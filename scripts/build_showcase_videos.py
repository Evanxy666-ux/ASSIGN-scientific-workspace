"""Render the local owner showcase outside the source tree, then validate both streams."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import wave
from uuid import uuid4

import imageio_ffmpeg
from synthesize_showcase_audio import synthesize
from mix_showcase_narration import mix, VTT, sound_design
from showcase_integrity import WAV, SOURCES, verify_sources, beat_grid_jumps, verify_capture, faststart

FF = imageio_ffmpeg.get_ffmpeg_exe()
HERE = Path(__file__).resolve().parent
HOME = Path("D:/ASSIGN")
QA = HOME / "qa/v082-biological-english-showcase"
BOX = HOME / "qa/v082-biological-english-showcase-handoff"
BGM = "ASSIGN_v0.8.2_Showcase_BGM_48k.m4a"
FULL = "ASSIGN_v0.8.2_Showcase_Full_1080p60.mp4"
INTRO = "ASSIGN_v0.8.2_Intro_15s_1080p60.mp4"
AUDIO_FULL = "ASSIGN_v0.8.2_Showcase_Full_48k.m4a"
AUDIO_INTRO = "ASSIGN_v0.8.2_Intro_15s_48k.m4a"
POSTER = "ASSIGN_v0.8.2_Poster_1080p.png"
SHEET = "contact_sheet_full.png"


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(p):
    return json.loads(p.read_bytes())


def signed_manifest(lock):
    matches = [path for path in QA.glob("candidate-manifest*.json")
               if path.resolve() == path and digest(path) == lock["release_manifest_sha256"]]
    check(len(matches) == 1, "Expected one approved candidate manifest")
    return read(matches[0])


def fence(a):
    state = read(BOX / "handoff_state.json")
    if state["active_lease_id"] != a.lease:
        print("FENCING_TOKEN_EXPIRED", flush=True)
        raise SystemExit(3)
    check(state["phase"] == "PHASE_V082_BIOLOGICAL_ENGLISH_SHOWCASE" and state["active_owner"] == "CODEX", "No active release")
    if a.mode == "formal":
        check(state["gate"] == "FORMAL_CUTOVER" and state["status"] == "CANDIDATE_APPROVED"
              and state["approved_artifact_lock"]["commit_sha"] == a.sha, "Formal release is locked")
        lock = state["approved_artifact_lock"]
        tree = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=HERE).decode().strip()
        sealed = signed_manifest(lock)
        check(tree == lock["tree_sha"] == sealed["tree_sha"] and sealed["commit_sha"] == a.sha,
              "Release manifest or tree mismatch")
        root = HOME / "releases" / a.sha
    else:
        check(state["gate"] == "CANDIDATE" and state["status"] in ("CODEX_WORKING", "CHANGES_REQUESTED"), "Candidate is locked")
        root = HOME / "qa/m4-10x-isolated/releases" / a.sha
    for repo in [HERE.parent, root]:
        check(subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo).decode().strip() == a.sha,
              "Unexpected release commit")
        check(not subprocess.check_output(["git", "status", "--porcelain"], cwd=repo), "Dirty checkout")


def video_hash(path):
    return subprocess.check_output([FF, "-nostdin", "-loglevel", "error", "-xerror", "-i", path,
                                    "-map", "0:v:0", "-c:v", "copy", "-f", "hash", "-hash",
                                    "sha256", "-"]).decode().strip().split("=")[1]


def atoms(stream, start, stop):
    while start < stop:
        stream.seek(start)
        header = stream.read(8)
        size = int.from_bytes(header[:4], "big")
        if size == 1:
            size = int.from_bytes(stream.read(8), "big")
        elif size == 0:
            size = stop-start
        check(len(header) == 8 and stream.tell() <= start+size <= stop, "Invalid MP4 atom")
        yield header[4:], (stream.tell(), start+size)
        start += size


def optional_subtitles(path):
    """MOV muxers may enable the first subtitle despite disposition=0. Clear only its tkhd enable bit."""
    count = 0
    with path.open("r+b") as stream:
        moov = dict(atoms(stream, 0, path.stat().st_size))[b"moov"]
        for kind, box in atoms(stream, *moov):
            if kind != b"trak":
                continue
            track = dict(atoms(stream, *box))
            handler = dict(atoms(stream, *track[b"mdia"]))[b"hdlr"][0]
            stream.seek(handler+8)
            if stream.read(4) in (b"sbtl", b"text", b"subt"):
                flags = track[b"tkhd"][0]+3
                stream.seek(flags)
                old = stream.read(1)[0]
                stream.seek(flags)
                stream.write(bytes([old & 0xfe]))
                count += 1
    check(count == 2, "Expected English and Chinese soft subtitles")


def mux(tmp, narration):
    args = [FF, "-hide_banner", "-nostdin", "-xerror", "-loglevel", "error"]
    for wav,name in [("15.wav",AUDIO_INTRO), ("75.wav",BGM), ("mix_75.wav",AUDIO_FULL)]:
        subprocess.run([*args, "-i", tmp/wav, "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
                        "-movflags", "+faststart", tmp/name],check=True)
        faststart(tmp/name)
    subprocess.run([*args,"-i",tmp/"opening.mp4","-i",tmp/AUDIO_INTRO,"-map","0:v:0","-map","1:a:0",
                    "-c","copy","-map_metadata","-1","-movflags","+faststart",tmp/INTRO],check=True)
    tracks = [("a:0", "eng", "English Academic Narration + Score and Molecular Foley"),
              ("a:1", "und", "Instrumental Score and Molecular Foley"),
              ("s:0", "eng", "English Narration"), ("s:1", "zho", "中文同步解说")]
    options = []
    for key, lang, title in tracks:
        for field, value in [("language", lang), ("title", title), ("handler_name", title)]:
            options.extend(["-metadata:s:"+key, field+"="+value])
        options.extend(["-disposition:"+key, "default" if key == "a:0" else "0"])
    subprocess.run([*args, "-i", tmp/"picture.mp4", "-i", tmp/AUDIO_FULL, "-i", tmp/BGM,
                    "-i", tmp/VTT["en"], "-i", tmp/VTT["zh"], "-map", "0:v:0", "-map", "1:a:0",
                    "-map", "2:a:0", "-map", "3:s:0", "-map", "4:s:0", "-map_metadata", "-1",
                    "-c:v", "copy", "-c:a", "copy", "-c:s", "mov_text", *options,
                    "-movflags", "+faststart", tmp/FULL], check=True)
    optional_subtitles(tmp/FULL)
    original = video_hash(tmp/"picture.mp4")
    check(video_hash(tmp/FULL) == original, "H.264 payload changed")
    info = subprocess.run([FF, "-hide_banner", "-i", tmp/FULL, "-map", "0", "-c", "copy", "-t", "0",
                           "-f", "null", "-"], capture_output=True, check=True).stderr.decode("utf8", "replace")
    streams = info.split("Output #")[0]
    lines = [s for s in streams.splitlines() if "Stream #" in s and ("Audio:" in s or "Subtitle:" in s)]
    check(len(lines) == 4 and sum("(default)" in line for line in lines) == 1 and "(default)" in lines[0],
          "Unexpected track selection")
    for line, (key, lang, title) in zip(lines, tracks):
        check(title in streams and (lang == "und" or "("+lang+")" in line)
              and ("mov_text" if key.startswith("s") else "aac") in line, "Missing track metadata")
    for index, file in enumerate(VTT.values()):
        raw = subprocess.check_output([*args, "-i", tmp/FULL, "-map", f"0:s:{index}", "-f", "webvtt", "-"])
        def content(text):
            return [line for line in text.splitlines() if line and not line.isdigit() and "-->" not in line]
        check(content(raw.decode()) == content((tmp/file).read_text(encoding="utf8")), "Subtitle round trip")
    return original, narration


def audio_master(tmp, video, name, seconds, index=0):
    master = tmp/name
    args = [FF, "-nostdin", "-hide_banner", "-xerror", "-loglevel", "error"]

    def read_audio(path, *output):
        track = index if path == tmp/video else 0
        return subprocess.check_output([*args, "-i", path, "-map", f"0:a:{track}", *output, "pipe:1"])

    def essence(path):
        return read_audio(path, "-c:a", "copy", "-f", "hash", "-hash", "sha256").decode().strip().split("=")[1]

    packets = essence(master)
    check(packets == essence(tmp/video), "AAC packets changed")
    decode = ("-t", str(seconds), "-f", "s16le")
    pcm = read_audio(master, *decode)
    check(pcm == read_audio(tmp/video, *decode), "Decoded track mismatch")
    pcm_sha = hashlib.sha256(pcm).hexdigest()
    from array import array
    clipped = sum(s in (-32768,32767) for s in array("h", pcm))
    check(not clipped and len(pcm)==seconds*48000*4, "Clipped or incomplete master")
    jumps = beat_grid_jumps(pcm)
    check(jumps == 0, "Beat discontinuity after decoding")
    from showcase_dsp import measure
    stats = measure(pcm, seconds)
    meter = subprocess.run([FF, "-hide_banner", "-nostdin", "-i", master, "-af",
                            "silencedetect=noise=-58dB:d=0.45,ebur128=peak=true", "-f", "null", "-"],
                           check=True, capture_output=True).stderr.decode(errors="replace")
    peak = float(re.findall(r"Peak:\s+([-\d.]+) dBFS", meter)[-1])
    check(peak <= -1.5 and stats["peak_dbfs"] <= -1.2 and -19 <= stats["rms_dbfs"] <= -13
          and "silence_start:" not in meter, "Level violation")
    return dict(sha256=digest(master), bytes=master.stat().st_size, codec="aac", sample_rate=48000,
                target_kbps=192, channels=2, duration_seconds=seconds, packet_sha256=packets,
                pcm_sha256=pcm_sha, beat_grid_jumps=jumps, video=video, stream_index=index,
                true_peak_dbtp=peak, clipped_samples=clipped, faststart=True, silence_over_450ms=False, **stats)


def verify_score(tmp):
    verify_sources()
    for seconds in (15, 75):
        print("Synthesizing", seconds, flush=True)
        wav = tmp / f"{seconds}.wav"
        synthesize(wav, seconds)
        check(digest(wav) == WAV[seconds], "Synthesis changed")
        with wave.open(str(wav), "rb") as f:
            check(beat_grid_jumps(f.readframes(f.getnframes())) == 0, "Beat discontinuity in synthesis")


def probe(path, frames):
    # Decode the complete elementary streams. Exactly one small luminance map per encoded frame.
    p = subprocess.run([FF, "-hide_banner", "-nostdin", "-xerror", "-i", path, "-an", "-vf",
                        "scale=96:54,format=gray", "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1"],
                       capture_output=True, check=True)
    streams = p.stderr.decode(errors="replace").split("Output #")[0]
    check(re.search(r"Video: h264.*yuv420p.*1920x1080.*\b60(?:\.00)? fps", streams), "Video format mismatch")
    check(re.search(r"Audio: aac.*48000 Hz, stereo", streams), "Audio format mismatch")
    check(("Duration: 00:01:15.00" if frames == 4500 else "Duration: 00:00:15.00") in streams, "Wrong duration")
    size = 96 * 54
    check(len(p.stdout) == frames * size, "Wrong decoded frame count")
    lo, hi, hashes = 255, 0, set()
    for i in range(0, len(p.stdout), size):
        frame = p.stdout[i:i + size]
        mean = sum(frame) / size
        lo, hi = min(mean, lo), max(mean, hi)
        hashes.add(hashlib.sha256(frame).digest())
        check(max(frame) - min(frame) > 50 and 6 < mean < 245, "Blank frame")
    check(len(hashes) >= frames * .99, "Repeated frames")
    audio = subprocess.run([FF, "-hide_banner", "-nostdin", "-xerror", "-i", path, "-vn",
                            "-af", "silencedetect=noise=-58dB:d=0.45,volumedetect", "-f", "null", "-"],
                           capture_output=True, check=True).stderr.decode(errors="replace")
    rms, peak = [float(re.search(key + r"_volume: ([-\d.]+) dB", audio)[1]) for key in ("mean", "max")]
    check(-24 <= rms <= -12 and peak < -.5 and "silence_start:" not in audio, "Audio out of bounds")
    with path.open("rb") as stream:
        atoms = []
        while raw := stream.read(8):
            length = int.from_bytes(raw[:4], "big")
            check(length >= 8, "Malformed MP4 container")
            atoms.append(raw[4:])
            stream.seek(length - 8, 1)
    check(atoms.index(b"moov") < atoms.index(b"mdat"), "MP4 is not streamable")
    return dict(codec="h264", pixel_format="yuv420p", fps=60, frames=frames, duration_seconds=frames/60,
                width=1920, height=1080, preset="medium", crf=16, faststart=True, audio="aac", target_kbps=192,
                sample_rate=48000, channels=2, rms_dbfs=rms, peak_dbfs=peak, unique_luma_maps=len(hashes),
                mean_luma_range=[round(lo, 2), round(hi, 2)], black_frames=0)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("formal","candidate"), required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--lease", required=True)
    parser.add_argument("--study", required=True)


    a = parser.parse_args()
    check(re.fullmatch("[a-f0-9]{40}", a.sha), "Full commit required")
    fence(a)
    from showcase_cinema import TITLE, EDIT, compose, contacts, verify_jobs
    from showcase_evidence import STUDY
    check(a.study==STUDY,"Study mismatch")
    target = QA/"promo"
    check(target.resolve()==target,"Indirect media root")
    verify_capture(target)
    if a.mode=="formal":
        # No post-review re-encoding or rewritten manifest. The cutover operator
        # archives and promotes this directory byte-for-byte before verification.
        sealed=signed_manifest(read(BOX/"handoff_state.json")["approved_artifact_lock"])
        official=HOME/"media/promo"
        check(official.resolve()==official and sealed["showcase_manifest_sha256"]==
              digest(target/"showcase_manifest.json")==digest(official/"showcase_manifest.json"),"Media lock mismatch")
        doc=read(official/"showcase_manifest.json")
        for name,info in doc["files"].items():
            check(name==Path(name).name and digest(official/name)==info["sha256"],"Published media mismatch")
        verify_capture(official)
        check(digest(official/"capture.json")==doc["capture_sha256"],"Capture mismatch")
        return
    selected=verify_jobs(QA/"veo_generation_ledger.json")
    tmp=QA/"showcase-render-cache"/uuid4().hex
    tmp.mkdir(parents=True)
    print("Render folder",tmp,flush=True)
    verify_score(tmp)
    fx=sound_design(FF,tmp,selected)
    narration=mix(FF,QA/"voice",tmp,digest(tmp/"75.wav"))
    fence(a)
    compose(FF,target/"plates",selected,tmp)
    fence(a)
    original,narration=mux(tmp,narration)
    contacts(tmp/FULL,tmp/SHEET)
    fence(a)
    video = {name: probe(tmp / name, n) for name, n in [(FULL,4500),(INTRO,900)]}
    video[FULL].update(video_hash=original, stream_copy=True, audio_tracks=2, subtitles=["eng", "zho"])
    audio = {AUDIO_INTRO: audio_master(tmp, INTRO, AUDIO_INTRO, 15),
             BGM: audio_master(tmp, FULL, BGM, 75, 1),
             AUDIO_FULL: audio_master(tmp, FULL, AUDIO_FULL, 75)}
    deliverables = (FULL, INTRO, POSTER, AUDIO_FULL, AUDIO_INTRO, BGM, *VTT.values())
    files = {n: {"sha256": digest(tmp/n), "bytes": (tmp/n).stat().st_size} for n in (*deliverables, SHEET)}
    manifest = "showcase_manifest.json"
    doc = dict(status="PASS",schema_version="2.0",commit_sha=a.sha,
               tree_sha=subprocess.check_output(["git","rev-parse","HEAD^{tree}"],cwd=HERE).decode().strip(),
               locked_title=TITLE,files=files,video=video,audio=audio,
               clock=dict(width=1920,height=1080,fps=60,frames=4500,first=0,last=4499,cuts=[r[0] for r in EDIT]),
               narration=narration,release_assets=[*deliverables,manifest],beat_grid_jumps=0,
               source_sha256=SOURCES,dry_wav_sha256=WAV,effects=fx,
               illustration="PDB 9J0I and EMD-61055, predicted poses and schematic membrane. Probes await validation.",
               visual_language="en", scientific_ledger_sha256=digest(QA/"scientific_shot_ledger.json"),
               ffmpeg_sha256=digest(Path(FF)),capture_sha256=digest(target/"capture.json"))
    (tmp/manifest).write_text(json.dumps(doc,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    fence(a)
    for name in [*files,manifest]:
        dst=target/name
        check(not dst.is_symlink() and (not dst.exists() or digest(dst)==digest(tmp/name)), "Unarchived media conflict")
    for name in [*files,manifest]:
        if not (target/name).exists():
            shutil.copyfile(tmp/name,target/name)
        check(digest(target/name)==digest(tmp/name),"Media copy failed")
    print("PASS",digest(target/manifest))


if __name__ == "__main__":
    main()
