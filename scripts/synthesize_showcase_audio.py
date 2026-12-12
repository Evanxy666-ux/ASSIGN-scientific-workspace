"""Original stereo score. Shared cues and voicings also drive the browser synthesizer."""
from array import array
from pathlib import Path
import argparse
import json
import math
import sys
import wave

RATE = 48000
SCORE = json.loads((Path(__file__).resolve().parents[1] /
                    "skill_agent_phase1_2/web/components/local-science/showcase-score.json").read_bytes())


def events():
    chords = SCORE["chords"]
    # Open fifths, sustained upper extensions and a slowly beating detuned layer.
    for bar in range(15):
        start = 5 * bar
        chord = chords[[0, 1, 2, 0, 1, 2, 3, 0, 2, 3, 0, 1, 2, 3, 0][bar]]
        for index, note in enumerate(chord):
            pan = (-.08, .25, -.56, .68, -.34)[index]
            level = (.26, .13, .115, .085, .067)[index]
            yield start, 6.45, note, level, pan, .78
            yield start, 6.55, note + .067, level * .56, -pan, 1.26
            if bar >= 11:
                yield start, 6.5, note + 12, .036, -pan, 1.55
        if 3 <= bar < 14:
            for tick in range(16):
                if tick % 2 and bar not in (7, 8, 9, 10, 12):
                    continue
                at = start + tick * .3125
                note = chord[SCORE["arpeggio"][tick % 8]] + 12
                yield at, .8, note, .116 if not tick % 4 else .18, (-1) ** (tick // 2) * .45, .009
                yield at + .234375, .6, note + 12, .032, (-1) ** (1 + tick // 2) * .65, .012
                if not tick % 4:
                    yield at, .57, chord[0] - 12, .24, 0, .02
    for i, at in enumerate(SCORE["cuts"]):
        yield at, 1.48, 33 if i % 2 else 38, .34, 0, .027
        if i:
            for n, pitch in enumerate([74, 81, 88, 93] if at in (7.5, 11, 67, 70.5) else [69, 81]):
                yield at + n * .064, 2.6 if n < 2 else 1.75, pitch, .145 / (1 + .3 * n), (-1)**n * .36, .012


def synthesize(path, seconds):
    if seconds not in (15, 75):
        raise ValueError("Duration must be 15 or 75 seconds")
    frames = RATE * seconds
    stereo = array("d", [0]) * (frames * 2)
    sin, cos = math.sin, math.cos
    for at, duration, note, level, pan, attack in events():
        start = round(at * RATE)
        if start >= frames:
            continue
        length = round(duration * RATE)
        rise = round(attack * RATE)
        phase = 2 * math.pi * 440 * 2 ** ((note - 69) / 12) / RATE
        left, right = level * math.sqrt(1 - pan), level * math.sqrt(1 + pan)
        for i in range(min(length, frames - start)):
            if i < rise:
                env = .5 - .5 * cos(math.pi * i / rise)
            else:
                remain = (length - i) / (length - rise)
                env = remain ** 4 if attack < .1 else .5 - .5 * cos(math.pi * remain)
            amp = sin(phase * i) * env
            idx = (start + i) * 2
            stereo[idx] += amp * left
            stereo[idx + 1] += amp * right
    gain = .86 / max(map(abs, stereo))
    pcm = array("h")
    fade = int((1.6 if seconds == 75 else .6) * RATE)
    for j, sample in enumerate(stereo):
        remain = frames - 1 - j // 2
        tail = 1 if remain >= fade else .5 - .5 * cos(math.pi * remain / fade)
        pcm.append(round(32767 * math.tanh(sample * gain * 1.24) * tail))
    if sys.byteorder != "little":
        pcm.byteswap()
    with wave.open(str(path), "wb") as out:
        out.setparams((2, 2, RATE, frames, "NONE", "not compressed"))
        out.writeframes(pcm.tobytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--seconds", type=int, choices=(15, 75), required=True)
    args = parser.parse_args()
    synthesize(args.output, args.seconds)
