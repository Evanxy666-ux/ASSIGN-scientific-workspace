"""Offline, dependency-free DSP measurements of 48 kHz stereo PCM."""
from array import array
from cmath import exp
from math import cos, log10, tau
import sys

N = 8192
WINDOW = [.5-.5*cos(tau*i/7999) for i in range(8000)]
TWIDDLE = [[exp(-1j*tau*k/(2*h)) for k in range(h)] for h in [2**b for b in range(13)]]
REVERSE = [int(f"{i:013b}"[::-1], 2) for i in range(N)]


def spectrum(mid):
    # Average 6 frames per point, then Hann-window one second and zero-pad.
    points = [sum(mid[i:i+6])*w for i, w in zip(range(0, 48000, 6), WINDOW)] + [0.]*(N-8000)
    x = [points[k] for k in REVERSE]
    for factors in TWIDDLE:
        h = len(factors)
        for start in range(0, N, 2*h):
            for i, factor in enumerate(factors, start):
                a, b = x[i], x[i+h]*factor
                x[i], x[i+h] = a+b, a-b
    y = [abs(v)**2 for v in x[:N//2]]
    total = max(1., sum(y))
    k = max(range(1, len(y)), key=y.__getitem__)
    return 1-sum(y[max(0,k-3):k+4])/total, sum(y[1536:])/total


def db(power):
    return round(10*log10(max(1.e-15, power)), 3)


def measure(pcm, seconds):
    if len(pcm) != seconds*192000:
        raise ValueError("Incomplete decoded stereo")
    levels, harmonic, bright = [], [], []
    mid_energy = side_energy = peak = 0
    for i in range(seconds):
        frames = array("h", pcm[i*192000:(i+1)*192000])
        if sys.byteorder != "little":
            frames.byteswap()
        peak = max(peak, max(frames), -min(frames))
        l,r = frames[::2],frames[1::2]
        mid = [x+y for x,y in zip(l,r)]
        m = sum(v*v for v in mid)
        s = sum((x-y)**2 for x,y in zip(l,r))
        mid_energy += m
        side_energy += s
        levels.append((s+m)/(48000*65536**2))
        ratio, high = spectrum(mid)
        harmonic.append(ratio)
        bright.append(high)
    bounds = [0,15,24,34,46,56,67,75] if seconds == 75 else [0,4,11,15]
    sections = [db(sum(levels[a:b])/(b-a)) for a,b in zip(bounds,bounds[1:])]
    return dict(rms_dbfs=db(sum(levels)/seconds), peak_dbfs=db((peak/32768)**2),
                side_to_mid_energy_ratio=round(side_energy/max(1,mid_energy), 5),
                harmonic_overtone_energy_ratio=round(sum(harmonic)/seconds, 5),
                spectral_method="1 s Hann mono, 8 kHz boxcar decimation, 8192 FFT, strongest bin +/-3 excluded",
                section_boundaries_s=bounds, section_rms_db=sections,
                section_range_db=round(max(sections)-min(sections),3),
                brightness_1500_4000=[round(sum(bright[a:b])/(b-a),6) for a,b in zip(bounds,bounds[1:])])
