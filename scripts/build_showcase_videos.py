"""Render the local owner showcase outside the source tree, then validate both streams."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import wave
from uuid import uuid4

import imageio_ffmpeg
from synthesize_showcase_audio import synthesize
from showcase_integrity import AUDIO, WAV, SOURCES, verify_sources, beat_grid_jumps

FF = imageio_ffmpeg.get_ffmpeg_exe()
HERE = Path(__file__).resolve().parent
HOME = Path("D:/ASSIGN")
QA = HOME / "qa/v072-smooth-showcase"
BOX = HOME / "qa/v072-smooth-showcase-handoff"
FULL = "ASSIGN_v0.7_Showcase_Full_1080p60.mp4"
INTRO = "ASSIGN_v0.7_Intro_15s_1080p60.mp4"
AUDIO_FULL = "ASSIGN_v0.7_Showcase_Full_48k.m4a"
AUDIO_INTRO = "ASSIGN_v0.7_Intro_15s_48k.m4a"
POSTER = "ASSIGN_v0.7_Poster_1080p.png"
SHEET = "contact_sheet_full.png"


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(p):
    return json.loads(p.read_bytes())


def fence(a):
    state = read(BOX / "handoff_state.json")
    if state["active_lease_id"] != a.lease:
        print("FENCING_TOKEN_EXPIRED", flush=True)
        raise SystemExit(3)
    check(state["phase"] == "PHASE_SMOOTH_SHOWCASE_RELEASE" and state["active_owner"] == "CODEX", "No active release")
    if a.mode == "formal":
        check(state["gate"] == "FORMAL_CUTOVER" and state["status"] == "CANDIDATE_APPROVED"
              and state["approved_artifact_lock"]["commit_sha"] == a.sha, "Formal release is locked")
        lock = state["approved_artifact_lock"]
        tree = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=HERE).decode().strip()
        check(tree == lock["tree_sha"] and digest(QA / "candidate-manifest.json") ==
              lock["release_manifest_sha256"], "Release manifest or tree mismatch")
        root = HOME / "releases" / a.sha
    else:
        check(state["gate"] == "CANDIDATE" and state["status"] in ("CODEX_WORKING", "CHANGES_REQUESTED"), "Candidate is locked")
        root = HOME / "qa/m4-10x-isolated/releases" / a.sha
    for repo in [HERE.parent, root]:
        check(subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo).decode().strip() == a.sha,
              "Unexpected release commit")
        check(not subprocess.check_output(["git", "status", "--porcelain"], cwd=repo), "Dirty checkout")


def capture(a, target):
    """Keep all approved plates and their evidence binding, including on a re-render."""
    fence(a)
    old = QA / "archive/v071-promo-backup" if a.mode == "formal" else HOME / "qa/v071-astral-score/promo"
    expected = {"candidate": "b5971467d6c58783aaa61914b01b9d07daa1071214c0dd462cb9e29947f2e9db",
                "formal": "c7d1ff21659c85f5771b33d4235a47cb9b7d7f90d961e6bf92453eb5eaa94adb"}
    manifest = old / "showcase_manifest.json"
    check(manifest.resolve() == manifest and digest(manifest) == expected[a.mode], "Unknown plate source")
    previous = read(manifest)
    doc = previous["capture"]
    check(doc["study"] == a.study and doc["structure_study"] == (a.model_study or a.study)
          and doc["mode"] == a.mode and len(doc["plates"]) == 21 and doc["facts"]
          and not doc["denied"], "Unverified capture")
    (target/"plates").mkdir(exist_ok=True, parents=True)
    for name, sha in [("capture.json", previous["capture_sha256"])] + [
            ("plates/"+n+".png", plate["sha256"]) for n, plate in doc["plates"].items()]:
        src, dst = old/name, target/name
        check(src.resolve() == src and dst.resolve() == dst and digest(src) == sha, "Invalid source plate")
        if not dst.exists() and a.mode == "candidate":
            shutil.copy2(src, dst)
        check(dst.stat().st_nlink == 1 and digest(dst) == sha, "Unexpected local plate")
    return old, previous


def checked_copy(source, dest, sha):
    check(source.resolve() == source and source.is_file() and source.stat().st_nlink == 1
          and not dest.exists() and dest.resolve() == dest, "Unsafe master path")
    shutil.copyfile(source, dest)
    check(digest(dest) == sha, "Unrecognized master")


def video_hash(path):
    return subprocess.check_output([FF, "-nostdin", "-loglevel", "error", "-xerror", "-i", path,
                                    "-map", "0:v:0", "-c:v", "copy", "-f", "hash", "-hash",
                                    "sha256", "-"]).decode().strip().split("=")[1]


def restore_approved(tmp, old, previous):
    """Reuse the exact approved containers, including their original AAC edit lists."""
    source = HOME / "media/promo-smooth"
    if not source.exists():
        source = QA / "archive/promo-smooth-approved-source"
    lock = source / "transition-mix.json"
    check(lock.resolve() == lock and lock.stat().st_nlink == 1 and
          digest(lock) == "9d9e5cec7017cae9a49029d1a8732a23ea4cdd72ac57478d19bbb9ddffc6507e",
          "Unverified transition mix")
    mix = read(lock)
    check(mix["original_manifest_sha256"] == digest(old / "showcase_manifest.json"), "Base mismatch")
    for video, audio in [(INTRO, AUDIO_INTRO), (FULL, AUDIO_FULL)]:
        track = mix["tracks"][video]
        check(track["audio"] == audio and digest(old/video) == previous["files"][video]["sha256"],
              "Unverified original")
        checked_copy(source/video, tmp/video, track["video_sha256"])
        checked_copy(source/audio, tmp/audio, track["audio_sha256"])
        check(video_hash(old/video) == video_hash(tmp/video) == track["copied_video_stream_sha256"],
              "Picture changed")
    for name in (POSTER, SHEET):
        checked_copy(old/name, tmp/name, previous["files"][name]["sha256"])
    return previous["clock"]


def audio_master(tmp, video, name, seconds):
    """Copy compressed packets, then verify stream identity and measure the delivered AAC."""
    master = tmp/name
    args = [FF, "-nostdin", "-hide_banner", "-xerror", "-loglevel", "error"]
    if not master.exists():
        subprocess.run([*args, "-i", tmp/video, "-map", "0:a:0", "-c:a", "copy",
                        "-movflags", "+faststart", master], check=True)

    def essence(path):
        return subprocess.check_output([*args, "-i", path, "-map", "0:a:0", "-c:a", "copy",
                                        "-f", "hash", "-hash", "sha256", "-"]).decode().strip().split("=")[1]

    packets = essence(master)
    check(packets == essence(tmp/video), "AAC packets changed")

    def decode(path):
        return subprocess.check_output([*args, "-i", path, "-vn", "-t", str(seconds), "-f", "s16le", "pipe:1"])

    pcm = decode(master)
    pcm_sha = hashlib.sha256(pcm).hexdigest()
    check((packets, pcm_sha) == AUDIO[seconds] and pcm == decode(tmp/video), "Soundtrack identity mismatch")
    jumps = beat_grid_jumps(pcm)
    check(jumps == 0, "Beat discontinuity after decoding")
    from showcase_dsp import measure
    stats = measure(pcm, seconds)
    meter = subprocess.run([FF, "-hide_banner", "-nostdin", "-i", master, "-af",
                            "silencedetect=noise=-58dB:d=0.45,ebur128=peak=true", "-f", "null", "-"],
                           check=True, capture_output=True).stderr.decode(errors="replace")
    peak = float(re.findall(r"Peak:\s+([-\d.]+) dBFS", meter)[-1])
    check(peak <= -1 and -19.5 <= stats["rms_dbfs"] <= -13 and "silence_start:" not in meter, "Level violation")
    check(.08 <= stats["side_to_mid_energy_ratio"] <= .80 and stats["harmonic_overtone_energy_ratio"] >= .22,
          "Stereo or harmonic threshold")
    if seconds == 75:
        for values in (stats["section_rms_db"], stats["brightness_1500_4000"]):
            check(min(values[3:5]) > max(values[0], values[-1]), "Climax not prominent")
        check(stats["section_range_db"] >= 2, "Flat dynamics")
    return dict(sha256=digest(master), bytes=master.stat().st_size, codec="aac", sample_rate=48000,
                target_kbps=192, channels=2, duration_seconds=seconds, packet_sha256=packets,
                pcm_sha256=pcm_sha, beat_grid_jumps=jumps, video=video, true_peak_dbtp=peak, silence_over_450ms=False, **stats)


def verify_score(tmp):
    verify_sources()
    for seconds in (15, 75):
        print("Synthesizing", seconds, flush=True)
        wav = tmp / f"{seconds}.wav"
        synthesize(wav, seconds)
        check(digest(wav) == WAV[seconds], "Synthesis changed")
        with wave.open(str(wav), "rb") as f:
            check(beat_grid_jumps(f.readframes(f.getnframes())) == 0, "Beat discontinuity in synthesis")


def encode(a, tmp):
    args = [FF, "-hide_banner", "-nostdin", "-loglevel", "error",
            "-f", "image2pipe", "-framerate", "60", "-c:v", "mjpeg", "-i", "pipe:0",
            "-i", tmp / "75.wav", "-i", tmp / "15.wav"]
    for idx, seconds, name in [(1, 75, FULL), (2, 15, INTRO)]:
        args.extend(["-map", "0:v:0", "-map", f"{idx}:a:0", "-t", str(seconds),
                     "-vf", "scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv420p",
                     "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-crf", "16",
                     "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                     "-r", "60", "-fps_mode", "cfr", "-c:a", "aac", "-ar", "48000",
                     "-ac", "2", "-b:a", "192k", "-movflags", "+faststart", tmp / name])
    fence(a)
    renderer = subprocess.Popen(["node", HERE / "render_showcase_frames.cjs", a.mode, tmp, "4500", str(a.workers)],
                                stdout=subprocess.PIPE)
    try:
        encoder = subprocess.Popen(args, stdin=renderer.stdout)
        renderer.stdout.close()
        try:
            started = time.monotonic()
            while encoder.poll() is None:
                try:
                    encoder.wait(30)
                except subprocess.TimeoutExpired:
                    fence(a)
                    check(time.monotonic()-started < 3600, "Encoding timeout")
            check(encoder.returncode == 0 and renderer.wait(30) == 0, "Incomplete frame stream")
        finally:
            if encoder.poll() is None:
                encoder.kill()
                encoder.wait()
    finally:
        if renderer.poll() is None:
            renderer.kill()
            renderer.wait()
    result = read(tmp / "clock.json")
    check(result["frames"] == 4500 and result["last"] == 4499, "Clock did not finish")
    return result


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
    parser.add_argument("--model-study")
    parser.add_argument("--workers", type=int, choices=range(1, 7), default=4)
    a = parser.parse_args()
    check(re.fullmatch("[a-f0-9]{40}", a.sha), "Full commit required")
    fence(a)
    target = HOME / "media/promo" if a.mode == "formal" else QA / "promo"
    check(target.resolve() == target, "Unsafe output path")
    tmp = QA / "showcase-render-cache" / (a.mode+"-"+uuid4().hex)
    tmp.mkdir(parents=True)
    print("Render folder", tmp, flush=True)
    old, previous = capture(a, target)
    verify_score(tmp)
    fence(a)
    clock = encode(a, tmp) if a.mode == "candidate" else restore_approved(tmp, old, previous)
    fence(a)
    video = {name: probe(tmp / name, n) for name, n in [(FULL,4500),(INTRO,900)]}
    if a.mode == "candidate":
        subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-i", tmp / FULL,
                        "-vf", r"select=not(mod(n\,150)),scale=512:288,tile=5x6:padding=6:margin=6:color=0x06141c",
                        "-frames:v", "1", tmp / SHEET], check=True)
    audio = {AUDIO_INTRO: audio_master(tmp, INTRO, AUDIO_INTRO, 15),
             AUDIO_FULL: audio_master(tmp, FULL, AUDIO_FULL, 75)}
    files = {n: {"sha256":digest(tmp/n), "bytes":(tmp/n).stat().st_size} for n in (FULL, INTRO, POSTER, SHEET, AUDIO_FULL, AUDIO_INTRO)}
    doc = dict(status="PASS", schema_version="1.0", commit_sha=a.sha,
               tree_sha=subprocess.check_output(["git","rev-parse","HEAD^{tree}"],cwd=HERE).decode().strip(),
               locked_title="ASSIGN: Agent-aSsisted, Structure-Informed and reference-Guided computational screeNing of small molecules",
               mode=a.mode, files=files, video=video, audio=audio,
               # Raw captures, local URLs and study identifiers are private, even on a public release.
               clock={k: clock[k] for k in ("width", "height", "fps", "frames", "first", "last", "jpeg_stream_sha256")},
               source_sha256=SOURCES, wav_sha256=WAV,
               ffmpeg_sha256=digest(Path(FF)), capture_sha256=digest(target / "capture.json"))
    fence(a)
    manifest = "showcase_manifest.json"
    (tmp/manifest).write_text(json.dumps(doc, ensure_ascii=False, indent=2)+"\n", encoding="utf8")
    for n in [*files,manifest]:
        dst = target/n
        check(dst.resolve() == dst and (not dst.exists() or dst.stat().st_nlink == 1), "Unsafe destination")
    for n in [*files,manifest]:
        if (target/n).exists():
            shutil.copy2(target/n, tmp/("prior-"+n))
        (tmp/n).replace(target/n)
    print(json.dumps(video), flush=True)
    print(target/manifest, digest(target/manifest), flush=True)


if __name__ == "__main__":
    main()