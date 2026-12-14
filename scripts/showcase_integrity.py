"""Bit-level contract for the approved smooth-cut soundtrack."""
from array import array
import hashlib
from pathlib import Path
from statistics import median
import sys


SOURCES = {
    "scripts/synthesize_showcase_audio.py": "4415f374c57a3b6eccbb0ccd7cedf4153076e9b08e5e14804c5083211d061abd",
    "scripts/showcase_dsp.py": "c09da525414f748c5c22f911c6a536ff6aa92cd51708935786714e909769cb67",
    "skill_agent_phase1_2/web/components/local-science/showcase-score.json":
        "25e5d9fb7184aca49bf8f8e19ec71b8e973af7e826cbc11dd8528e8c34f9854f",
}
AUDIO = {
    15: ("b48bbe51014fd9741906164b3ee5c8c0a7d2eda5717bab9a69a6339ad62a5b77",
         "0182f34dfba3f3f7fe12125ca6e5232ec23e3ba30511c9a844751f2ec697f287"),
    75: ("17fdd927a3c21245d3818f65c09e08a0a748c901fdf3577ab328ac24dddd8330",
         "8f8476fd542ac8f5638899c2324f33e35f621ea9152e6ad53d71d33c04d66bf8"),
}
WAV = {15: "d1492234758b33e25bb2c7da22f3051a511bb3084c24ce5f5736a75229d3d82b",
       75: "385a7d7d69e73cbbd1eee077a0efa3fc5ab890c457ec33afb377ad0bd0c5bb74"}


def verify_sources():
    root = Path(__file__).resolve().parents[1]
    for name, sha in SOURCES.items():
        if hashlib.sha256((root/name).read_bytes()).hexdigest() != sha:
            raise ValueError("Unapproved soundtrack source: "+name)


def beat_grid_jumps(pcm):
    """Detect step changes on the 96 BPM grid in stereo 48 kHz signed PCM16."""
    if len(pcm) % 4:
        raise ValueError("Partial stereo frame")
    data = array("h", pcm)
    if sys.byteorder != "little":
        data.byteswap()

    def delta(i):
        return max(abs(data[i]-data[i-2]), abs(data[i+1]-data[i-1]))

    count = 0
    for t in range(60000, len(data)-480, 60000):
        floor = median(delta(i) for i in range(t-480, t+482, 2) if i != t)
        if delta(t) > max(1150, 7*floor):
            count += 1
    return count
