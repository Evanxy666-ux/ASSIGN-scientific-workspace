"""An original score for ASSIGN. Deterministic 48 kHz offline instrument rack."""
from array import array
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import json
from math import exp, sin, tanh, tau, cos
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
    cutoff = 650.
    for j in range(0, len(x), 96):
        t = (origin+j)/RATE
        # Interpolate through the scene boundaries rather than stepping filter states.
        curve = [(0,650),(15,1400),(33,2200),(35,2630),(50,3650),(53,3700),
                 (56.6,2600),(64,2020),(67,1320),(75,900)]
        for (t0,y0),(t1,y1) in zip(curve,curve[1:]):
            if t <= t1:
                w = max(0.,(t-t0)/(t1-t0))
                cutoff = y0+(y1-y0)*w*w*(3-2*w)
                break
        f = 2*sin(.5*tau*cutoff/RATE)
        for i in range(j, min(len(x), j+96)):
            low += f*band
            band += f*(x[i]-low-1.05*band)
            x[i] = low


def section(block, seconds):
    # Pre-roll the effects from score time, then overlap two neighbouring tails.
    start = block*BLOCK
    origin = max(0, start - 2*RATE)
    end = min(seconds*RATE, start+BLOCK+LAP)
    size = end-origin
    left, right = [0.]*size, [0.]*size

    # Keep the deep pulse, brushes and transitions out of the echo send.
    dry = [0.]*size
    mist_l, mist_r = [0.]*size, [0.]*size
    def span(t, length):
        a = round(t*RATE)-origin
        return a, range(max(0, a), min(size, a+round(length*RATE)))

    def pad(t, length, note, cents, gain, channel, offset):
        a, play = span(t, length+.62)
        if not play:
            return
        lut = bank("pad")
        step = hz(note+cents/100)*TABLE/RATE
        phase = offset+step*(play.start-a)
        stop = a+round(length*RATE)
        for i in play:
            u = min(1., (i-a)/29760, (stop+29760-i)/29760)
            level = gain*u*u*(3-2*u)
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

    def thump(t, gain):
        a, play = span(t, .59)
        for i in play:
            r = (i-a)/RATE
            phase = tau*(48*r + 67*.038*(1-exp(-r/.038)))
            v = gain*exp(-10*r)*(1-exp(-210*r))*(sin(phase)+.24*sin(phase*2)+.08*sin(phase*3))
            dry[i] += v*min(1., (a+28320-i)/800)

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
                v = gain*band*(p*sin(.5*tau*p)**2 if rise else sin(.5*tau*p)*exp(-3*p))
                mist_l[i] += v*(1-pan)
                mist_r[i] += v*(1+pan)

    short = seconds == 15
    tune = SCORE["melody"]+SCORE["introEnd" if short else "answer"]
    bars = [(i*4*BEAT, chord) for i, chord in enumerate(SCORE["chords"])]
    if short:
        bars = bars[:5]+[(11, SCORE["cadence"])]
    else:
        bars[-1] = (70.5, SCORE["cadence"])
    ends = [t for t, _ in bars[1:]]+[seconds-.85]
    def fade(u):
        x = max(0., min(1., u))
        return x*x*(3-2*x)
    def energy(t):
        return fade((t-30)/6)*fade((58-t)/5)
    def room(t):
        # Give the outgoing plate 320 ms to leave and the new window 530 ms to settle.
        return min(fade((cut-t-.07)/.45) if t<cut else fade((t-cut-.07)/.53)
                   for cut in SCORE["cuts"] if cut<seconds)
    def space(t):
        return min(fade((cut-t-.18)/.59) if t<cut else fade((t-cut-.14)/.61)
                   for cut in ([11] if short else SCORE["rises"]))
    # Cosine dip starts just BEFORE a kick. No sawtooth reset at a beat.
    beat = round(BEAT*RATE)
    duck = [1.-.29*(.5+.5*cos(.5*tau*min(1., min(i/10800,(beat-i)/2400)))) for i in range(beat)]
    for (t, chord), stop in zip(bars, ends):
        level = .047+.016*energy(t)+.002*fade((t-52)/6)*fade((68-t)/4)
        for j, (note, detune) in enumerate(zip(chord[1:], (5, 7, 9, 6, 11))):
            pad(t, stop-t, note, -detune, level, left, j*813)
            pad(t, stop-t, note, detune, level, right, j*813+511)
    filter_pad(left, origin)
    filter_pad(right, origin)

    for (t, chord), stop in zip(bars, ends):
        last = t == (11 if short else 70.5)
        a, play = span(t, stop-t)
        if play:
            lut = bank("bass")
            root = chord[0]
            step = TABLE*hz(root)/RATE
            walk = TABLE*hz(root+(7 if root <= 41 else -5))/RATE
            turn = a+round(3*BEAT*RATE) if 15 <= t < 56 else play.stop
            elapsed = max(0,play.start-turn)
            glide = min(1920,elapsed)
            phase = step*(play.start-a)+(walk-step)*(glide*(glide-1)/3840+elapsed-glide)
            amp = .117+.038*energy(t)
            release = round(stop*RATE)-origin
            for i in play:
                side = duck[(i-a)%beat] if t<66 and not last else 1.
                v = amp*side*min(1., (i-a)/3600, (release-i)/6600)*lut[int(phase) & 4095]
                dry[i] += v
                phase += step+(walk-step)*min(1.,max(0.,(i-turn)/1920)) if 15<=t<56 else step
        if last or t >= 67:
            continue
        for k in range(16):
            u = t+k*BEAT/4
            if u >= min(stop,67):
                break
            lift = energy(u)
            gap = space(u)
            clarity = room(u)
            # Half-time bed. Let the melody carry the landing, especially at 15 and 56 s.
            kick = (0,8,14) if 36<u<53 else (0,8) if 15<=u<55 else (0,)
            if k in kick and u < 65 and gap>.32:
                thump(u, (.145+.094*fade((u-12)/6)+.079*lift)*(.52 if k%4 else 1)*(.6+.4*clarity)*gap)
            if 5 <= u < 55 and k%2==0 and (u>=15 or k%4==2):
                air(u, .108, (.034+.042*fade((u-13)/4)+.036*lift)*(.48 if k%4 != 2 else 1)*gap*(.24+.76*clarity),
                    .43 if k%4 else -.38)
            # Plucks answer the lead, never double its onset.
            if 4 <= u < 65 and k%2==0 and (15<=u<55 or k%4==2):
                index = SCORE["harp"][(k//2+int(t/2.5)*3)%16]
                accent = (1., .74, .89, .69)[(k//2)%4]
                nearby = min(abs(note_time-u) for note_time,_ in tune)
                velocity = (.052+.027*lift)*accent*gap*(.25+.75*clarity)*(.22+.78*fade(nearby/.29))
                if velocity>.005:
                    ring(u+.012, chord[index]+12, "harp", velocity,
                         -.40 if k%4 else .42, .143, .018)

    for n,(t,note) in enumerate(tune):
        lift = energy(t)
        spacing = tune[n+1][0]-t if n+1<len(tune) else 2.
        velocity = (.152+.038*lift)*(.86 if note>81 else 1)
        if n and t-tune[n-1][0] < .69:
            velocity *= .81
        if (short and t>11) or t>=67:
            velocity *= .86
        if 55.9 <= t < 57:
            velocity *= .87
        # The visual lock is a timbre change within the note, not a second bell.
        bell = 1 if any(abs(t-point)<.27 for point in SCORE["locks"]) else 0
        attack = .020+.026*(1-room(t))
        ring(t,note,"glass",velocity*(.85+.06*bell),-.10-.07*lift,min(.25,spacing*.27),attack)
        ring(t+.003,note,"body",velocity*.61,.14,min(.48,spacing*.37),attack+.022)
        ring(t+.010,note-12,"harp",velocity*(.35+.43*lift),.30,min(.32,spacing*.33),attack+.012)
        if lift>.15:
            ring(t+.024,note+.08,"harp",velocity*.24*lift,-.48,.14,.038)
        if t>=56 or (short and t>=11):
            ring(t+.026,note-12,"body",.039,-.32,.48,.12)
    if not short:
        for t in SCORE["rises"]:
            # A low, single passing breath in stereo. Its tail is silent before the cut.
            # Late passages resolve with strings. Avoid a repeated hiss on every edit.
            level = {15:.021, 24:.010, 34:.023, 46:.014, 56:.011, 67:.006}[t]
            air(t-1.48,1.30,level,-.34,True)
            air(t-1.43,1.25,level,.34,True)

    # Two pairs of mutually prime comb lengths, mixed with a normalized
    # Hadamard feedback matrix. A dotted eighth echo swaps channels.
    combs = [[0.]*n for n in (1499,1789,2017,2311)]
    c1,c2,c3,c4 = combs
    dl,dr = [0.]*22500,[0.]*22500
    out = array("h")
    echo_l=echo_r=0.
    send=0.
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
        if i%192==0:
            clock=(origin+i)/RATE
            send = (.17+.83*room(clock))*(.32+.68*space(clock))
        echo_l += .16*(y-echo_l)
        echo_r += .16*(x-echo_r)
        dl[j],dr[j] = echo_l+.18*h,echo_r+.18*l
        if origin+i < start:
            continue
        scale = min(1., (origin+i)/1600, (seconds*RATE-1-origin-i)/(RATE*1.45))
        x += .133*(p-r)+.076*send*l+dry[i]+mist_l[i]
        y += .133*(q-s)+.076*send*h+dry[i]+mist_r[i]
        out.append(int(26000*tanh(1.54*x)*scale))
        out.append(int(26000*tanh(1.54*y)*scale))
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
