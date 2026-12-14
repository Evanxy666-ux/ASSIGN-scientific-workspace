"""An original score for ASSIGN. Deterministic 48 kHz offline instrument rack."""
from array import array
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import json
from math import exp, sin, tanh, tau
import os
from pathlib import Path
import random
import subprocess
import sys
import wave

SCORE = json.loads((Path(__file__).resolve().parents[1] /
    "skill_agent_phase1_2/web/components/local-science/showcase-score.json").read_bytes())
RATE = 48000
BEAT = 60 / SCORE["bpm"]
BLOCK = RATE * 5
LAP = 2400
TABLE = 4096


def hz(note):
    return 440 * 2 ** ((note - 69) / 12)


@lru_cache(None)
def bank(voice):
    # Limited partials even at the highest written note. FM ratios are integral
    # so that the table wraps without a discontinuity.
    s = [sin(i * tau / TABLE) for i in range(TABLE)]
    if voice == "glass":
        return [(.72*sin(i*tau/TABLE + .64*s[2*i % TABLE]) + .26*s[i] +
                 .17*s[4*i % TABLE] + .08*s[7*i % TABLE]) for i in range(TABLE)]
    if voice == "pad":
        partials = [(.65/k + (.35*(-1)**(k//2)/k**2 if k % 2 else 0))
                    * (1 - k/24) for k in range(1, 23)]
    else:
        partials = {"harp": [1, .48, .18, .08, .09, .05, .025],
                    "bass": [1, .26, .1], "body": [1, .11, .04]}[voice]
    wavelet = [0.] * TABLE
    for k, gain in enumerate(partials, 1):
        for i in range(TABLE):
            wavelet[i] += gain*s[(i*k) & 4095]
    return wavelet


def filter_pad(x, origin):
    low = band = 0.
    for j in range(0, len(x), 96):
        t = (origin+j)/RATE
        if t < 15:
            cutoff = 650+50*t
        elif t < 34:
            cutoff = 1400+800*(t-15)/19
        elif t < 56:
            cutoff = 2600+1200*(t-34)/22
        elif t < 67:
            cutoff = 2600-600*(t-56)/11
        else:
            cutoff = 1300-400*(t-67)/8
        f = 2*sin(.5*tau*cutoff/RATE)
        for i in range(j, min(len(x), j+96)):
            low += f*band
            band += f*(x[i]-low-1.05*band)
            x[i] = low


def section(block, seconds):
    # Pre-roll the effects from score time, then overlap two neighbouring tails.
    start = block*BLOCK
    origin = max(0, start - RATE)
    end = min(seconds*RATE, start+BLOCK+LAP)
    size = end-origin
    left, right = [0.]*size, [0.]*size

    def span(t, length):
        a = round(t*RATE)-origin
        return a, range(max(0, a), min(size, a+round(length*RATE)))

    def pad(t, length, note, cents, gain, channel, offset):
        a, play = span(t, length+.72)
        if not play:
            return
        lut = bank("pad")
        step = hz(note+cents/100)*TABLE/RATE
        phase = offset+step*(play.start-a)
        stop = a+round(length*RATE)
        attack, tail = gain/(.49*RATE), gain/(.72*RATE)
        for i in play:
            level = (i-a)*attack if i < a+23520 else gain if i < stop else (stop+34560-i)*tail
            channel[i] += level*lut[int(phase) & 4095]
            phase += step

    def ring(t, note, voice, gain, pan, decay, attack=.013):
        a, play = span(t, decay*6)
        finish = a+round(decay*6*RATE)
        attack_samples = attack*RATE
        if not play:
            return
        lut = bank(voice)
        step = TABLE*hz(note)/RATE
        phase = step*(play.start-a)
        amp = gain*exp(-(play.start-a)/(decay*RATE))
        loss = exp(-1/(decay*RATE))
        rise = 1/(attack*RATE)
        for i in play:
            v = amp*lut[int(phase) & 4095]
            if i < a+attack_samples:
                v *= (i-a)*rise
            if i >= finish-480:
                v *= (finish-i)/480
            left[i] += v*(1-pan)
            right[i] += v*(1+pan)
            phase += step
            amp *= loss

    def thump(t, gain, tom=False):
        a, play = span(t, .59)
        for i in play:
            r = (i-a)/RATE
            phase = tau*((81 if tom else 48)*r + 67*.038*(1-exp(-r/.038)))
            v = gain*exp(-10*r)*(1-exp(-210*r))*(sin(phase)+.24*sin(phase*2)+.08*sin(phase*3))
            left[i] += v
            right[i] += v

    def air(t, length, gain, pan, rise=False):
        a, play = span(t, length)
        if not play:
            return
        noise = random.Random(round(t*RATE)+1207).random
        low = band = 0.
        for i in range(a, play.stop):
            p = (i-a)/(length*RATE)
            f = .06+.39*p*p if rise else .83
            low += f*band
            band += f*(noise()-.5-low-.86*band)
            if i >= 0:
                v = gain*band*(p*p*sin(2.92*p) if rise else sin(3.14*p)*exp(-3*p))
                left[i] += v*(1-pan)
                right[i] += v*(1+pan)

    short = seconds == 15
    bars = [(i*4*BEAT, chord) for i, chord in enumerate(SCORE["chords"])]
    if short:
        bars = bars[:5]+[(11, SCORE["cadence"])]
    else:
        bars[-1] = (70.5, SCORE["cadence"])
    ends = [t for t, _ in bars[1:]]+[seconds-.85]
    for (t, chord), stop in zip(bars, ends):
        level = .042 if t < 15 else .043 if t < 34 else .058 if t < 56 else .05 if t < 67 else .04
        for j, (note, detune) in enumerate(zip(chord[1:], (5, 7, 9, 6, 11))):
            pad(t, stop-t, note, -detune, level, left, j*813)
            pad(t, stop-t, note, detune, level, right, j*813+511)
    filter_pad(left, origin)
    filter_pad(right, origin)

    for (t, chord), stop in zip(bars, ends):
        peak = 34 <= t < 56
        last = t == (11 if short else 70.5)
        a, play = span(t, stop-t)
        if play:
            lut = bank("bass")
            root = chord[0]
            step = TABLE*hz(root)/RATE
            walk = TABLE*hz(root+(7 if root <= 41 else -5))/RATE
            turn = a+round(3*BEAT*RATE) if 15 <= t < 56 else play.stop
            phase = step*(min(turn,play.start)-a)+walk*max(0,play.start-turn)
            amp = .152 if peak else .115 if 15 <= t < 67 else .109
            release = round(stop*RATE)-origin
            for i in play:
                side = min(1., .50+((i-a)%30000)/16000)
                v = amp*side*min(1., (i-a)/3600, (release-i)/6600)*lut[int(phase) & 4095]
                left[i] += v
                right[i] += v
                phase += step if i < turn else walk
        if last or t >= 67:
            continue
        for k in range(16):
            u = t+k*BEAT/4
            if u >= min(stop,67):
                break
            if k in ((0,6,8,14) if 34 <= u < 56 else (0,8) if 15 <= u < 56 else (0,)):
                thump(u, (.375 if peak else .279 if u >= 15 else .14)*(.7 if k%4 else 1))
            if (15 <= u < 56 and (k%2 == 0 or peak)) or (4 <= u < 15 and k%4 == 2):
                air(u, .114 if k%2 == 0 else .064, (.138 if peak else .072 if u < 15 else .096)*(.55 if k%4 != 2 else 1),
                    .53 if k%4 else -.48)
            if u >= 4 and (k%2 == 0 or peak and k in (3,11,15)) and (u < 56 or k%4 == 0):
                index = SCORE["harp"][(k//2+int(t/2.5)*3)%16]
                accent = (1., .74, .89, .69)[(k//2)%4]
                ring(u+.008, chord[index]+12, "harp", (.086 if peak else .056)*accent,
                     -.52 if k%4 else .54, .125, .007)

    for t, note in SCORE["melody"] + SCORE["introEnd" if short else "answer"]:
        peak = 34 <= t < 56
        power = .192 if peak else .15 if t < 15 or t >= 56 else .131
        # A short glass transient blooms into the quieter wooden body. Yield
        # to the upper register on the title and the final upward run.
        if note > 81:
            power *= .79
        if short and t > 11:
            power *= .79
        ring(t, note, "glass", power*.94, -.22 if peak else -.07, .21, .009)
        ring(t+.006, note, "body", power*.52, .18, .43, .026)
        ring(t+.012, note-12, "harp", power*(.81 if peak else .33), .38, .31)
        if peak:
            ring(t+.032, note+.08, "harp", power*.31, -.59, .115)
        elif t >= 56 or (short and t >= 11):
            ring(t+.07, note-12, "body", .047, -.37, .59, .11)
    for t in SCORE["locks"]:
        if t < seconds:
            cue = .28*(.192 if 34 <= t < 56 else .15)
            ring(t, 86 if t != 49.5 else 88, "glass", cue, .27, .16)
            thump(t, cue, True)
    if not short:
        for t in SCORE["rises"]:
            air(t-1.2, 1.2, .082, -.42, True)
            air(t-1.17, 1.17, .082, .42, True)
            if t < 67:
                thump(t, .215, True)

    # Two pairs of mutually prime comb lengths, mixed with a normalized
    # Hadamard feedback matrix. A dotted eighth echo swaps channels.
    combs = [[0.]*n for n in (1499,1789,2017,2311)]
    c1,c2,c3,c4 = combs
    dl,dr = [0.]*22500,[0.]*22500
    out = array("h")
    for i in range(size):
        x,y = left[i],right[i]
        a,b,c,d = i%1499,i%1789,i%2017,i%2311
        p,q,r,s = c1[a],c2[b],c3[c],c4[d]
        c1[a] = x+.355*(p+q+r+s)
        c2[b] = y+.355*(p-q+r-s)
        c3[c] = x+.355*(p+q-r-s)
        c4[d] = y+.355*(p-q-r+s)
        j = i%22500
        l, h = dl[j],dr[j]
        dl[j],dr[j] = y+.32*h,x+.32*l
        if origin+i < start:
            continue
        scale = min(1., (origin+i)/1600, (seconds*RATE-1-origin-i)/(RATE*1.45))
        x += .175*(p-r)+.19*l
        y += .175*(q-s)+.19*h
        out.append(int(26000*tanh(1.41*x)*scale))
        out.append(int(26000*tanh(1.41*y)*scale))
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


def synthesize(path, seconds):
    if seconds not in (15, 75):
        raise ValueError("Expected 15 or 75 seconds")

    def render(i):
        return subprocess.check_output([sys.executable, "-B", __file__, "--part", str(i), str(seconds)],
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    with ThreadPoolExecutor(min(15, os.cpu_count() or 1)) as pool, wave.open(str(path), "wb") as target:
        target.setparams((2, 2, RATE, seconds*RATE, "NONE", "PCM"))
        previous = b""
        for pcm in pool.map(render, range(seconds//5)):
            if previous:
                old, new = array("h", previous), array("h", pcm[:4*LAP])
                if sys.byteorder != "little":
                    old.byteswap()
                    new.byteswap()
                for i in range(2*LAP):
                    new[i] = old[i]+int((new[i]-old[i])*(i//2)/LAP)
                if sys.byteorder != "little":
                    new.byteswap()
                pcm = new.tobytes()+pcm[4*LAP:]
            target.writeframesraw(pcm[:4*BLOCK])
            previous = pcm[4*BLOCK:]


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--part":
        sys.stdout.buffer.write(section(int(sys.argv[2]), int(sys.argv[3])))
    else:
        synthesize(sys.argv[1], int(sys.argv[2]))
