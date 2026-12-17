"""Build the 75 s English master from the six approved Ryan takes and the frozen score.

The online synthesis command is separate and opt-in. Production builds only read
locally approved takes and never contact the speech service.
"""
import argparse
from array import array
import hashlib
import json
import math
from pathlib import Path
import subprocess
import wave

if __package__:
    from .showcase_integrity import WAV, beat_grid_jumps
else:
    from showcase_integrity import WAV, beat_grid_jumps

F = 48000
ATTACK, RELEASE = 13440, 24960
DUCK_DB = 9.8
DOC = Path(__file__).resolve().parents[1] / "skill_agent_phase1_2/web/components/local-science/showcase-narration.json"
VTT = {lang: f"ASSIGN_v0.8.2_Showcase_Subtitles_{lang.upper()}.vtt" for lang in ("en", "zh")}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def script():
    doc = json.loads(DOC.read_bytes())
    cues = doc["cues"]
    require(len(cues) == 6 and doc["voice"] == "en-GB-RyanNeural", "Wrong script")
    starts = (15.30, 24.35, 34.35, 46.30, 56.35, 67.30)
    ends = (23.55, 33.55, 45.55, 55.55, 66.55, 72.45)
    for cue, start, end in zip(cues, starts, ends):
        require(type(cue["rate"]) is int and -4 <= cue["rate"] <= 6, "Narration rate outside documentary limits")
        require(cue["start"] == start < cue["speechEnd"] <= cue["end"] == end, "Cue outside act")
    return doc


def pronounce(doc, cue):
    text = cue["en"]
    for term, spoken in doc["pronunciations"].items():
        text = text.replace(term, spoken)
    return text


async def record(folder):
    import edge_tts
    doc = script()
    folder.mkdir(parents=True, exist_ok=False)
    for cue in doc["cues"]:
        take = edge_tts.Communicate(pronounce(doc, cue), doc["voice"], rate=f"{cue['rate']:+d}%")
        await take.save(str(folder/(cue["id"]+".mp3")))


def stamp(seconds):
    minutes, ms = divmod(round(seconds*1000), 60000)
    return f"00:{minutes:02}:{ms//1000:02}.{ms%1000:03}"


def subtitles(cues, lang):
    return "WEBVTT\n\n" + "\n\n".join(
        f"{i}\n{stamp(c['start'])} --> {stamp(c['speechEnd'])}\n{c[lang]}"
        for i, c in enumerate(cues, 1)) + "\n"


def ramp(progress):
    return .5 - .5*math.cos(math.pi*min(1., max(0., progress)))


def envelope(index, start, end):
    """Frame-accurate cosine rise, hold and release. Non-overlapping phrase envelopes."""
    if index < start:
        return ramp(1+(index-start)/ATTACK)
    return ramp(1-(index-end)/RELEASE) if index > end else 1.


def rms(x):
    return 10*math.log10(max(1, sum(n*n for n in x)/len(x))/32768**2)


def soft_peak(sample, knee, headroom):
    if abs(sample) <= knee:
        return sample
    return math.copysign(knee+headroom*math.tanh((abs(sample)-knee)/headroom), sample)


def wav(path, stereo):
    with wave.open(str(path), "wb") as out:
        out.setparams((2, 2, F, 0, "NONE", "NONE"))
        out.writeframes(stereo.tobytes())


def filtered(ff, path, effects, channels):
    return subprocess.check_output([ff, "-nostdin", "-loglevel", "error", "-xerror", "-i", path,
                                    "-af", effects, "-ar", str(F), "-ac", str(channels), "-f", "f32le", "-"])


def phrase(ff, folder, cue):
    path = folder/(cue["id"]+".mp3")
    require(path.resolve() == path and hashlib.sha256(path.read_bytes()).hexdigest() == cue["mp3Sha256"],
            "Unapproved voice take")
    # Decoder padding only. Check the discarded region to catch incomplete final consonants.
    data = array("f", filtered(ff, path, "aresample=48000", 1))
    start = cue["headMs"]*48
    n = round((cue["speechEnd"]-cue["start"])*F)
    require(start+n < len(data) and max(map(abs, data[:start]+data[start+n:])) < .001, "Speech outside trim")
    clean = array("f", filtered(ff, path, "aresample=48000,highpass=f=80:p=2,"
                  "equalizer=f=270:t=q:w=1:g=-1.3,equalizer=f=2700:t=q:w=0.85:g=1.1,highshelf=f=6300:g=-3.2,"
                  "acompressor=threshold=0.11:ratio=2.3:attack=7:release=94:knee=2.8", 1))
    # Dual mono centre. Soft limiting acts on high peaks only.
    samples = [clean[start+i]*ramp(min(i,n-1-i)/1200) for i in range(n)]
    gain = 32768*10**(-15.55/20)/math.sqrt(sum(x*x for x in samples)/n)
    return array("h", (round(soft_peak(x*gain, 16100, 4850)) for x in samples))


def mix(ff, folder, out, bed_sha256=None):
    doc = script()
    music = out/"75.wav"
    require(hashlib.sha256(music.read_bytes()).hexdigest() == (bed_sha256 or WAV[75]), "Changed score")
    with wave.open(str(music), "rb") as file:
        base = array("h", file.readframes(75*F))
    band = array("f", filtered(ff, music, "equalizer=f=1897.3666:t=h:w=2600:g=-3", 2))
    require(len(base) == len(band) == F*150, "Wrong duration")
    voice = array("h", [0])*len(base)
    bed = base[:]
    master = base[:]
    rows = []
    depth = 10**(-DUCK_DB/20)
    for cue in doc["cues"]:
        speech = phrase(ff, folder, cue)
        s, e = (round(cue[k]*F) for k in ("start", "speechEnd"))
        if rows:
            require(round(rows[-1]["end"]*F)+RELEASE <= s-ATTACK, "Ducking envelopes overlap")
        for i in range(s-ATTACK, e+RELEASE):
            a = envelope(i,s,e)
            vol = 1-(1-depth)*a
            v = speech[i-s] if s <= i < e else 0
            for j in (2*i, 2*i+1):
                voice[j] = v
                bed[j] = round((base[j]*(1-a)+band[j]*32768*a)*vol)
                master[j] = round(soft_peak(bed[j]+v, 21100, 3500))
        original, ducked, spoken = rms(base[2*s:2*e]), rms(bed[2*s:2*e]), rms(speech)
        row = dict(id=cue["id"], start=s/F, end=e/F, rate_percent=cue["rate"], voice_rms_dbfs=round(spoken,3),
                   bed_rms_dbfs=round(ducked,3), duck_db=round(original-ducked,3), snr_db=round(spoken-ducked,3))
        print(row, flush=True)
        require(-18.5 <= spoken <= -14.5 and 7.5 <= original-ducked <= 10.5 and spoken-ducked >= 7.5, "Voice balance")
        rows.append(row)
    require(not any(voice[:15*F*2]) and not any(voice[round(72.6*F)*2:]), "Voice leaked")
    require(master[:round(14.8*F)*2] == base[:round(14.8*F)*2] and master[round(73.05*F)*2:] == base[round(73.05*F)*2:], "Music drift")
    require(-19 <= rms(master) <= -13 and not beat_grid_jumps(master.tobytes()), "Mixed master level or beat grid")
    for stem, samples in [("voice",voice), ("ducked",bed), ("mix",master)]:
        wav(out/f"{stem}_75.wav", samples)
    for lang, name in VTT.items():
        (out/name).write_bytes(subtitles(doc["cues"], lang).encode())
    return dict(voice=doc["voice"], cues=rows, script_sha256=hashlib.sha256(DOC.read_bytes()).hexdigest(),
                cosine_attack_ms=280, cosine_release_ms=520, gain_reduction_db=DUCK_DB, midrange_db=-3,
                rms_dbfs=round(rms(master),3), voice_outside_max_abs=0, opening_and_tail_pcm_identical=True,
                mix_pcm_sha256=hashlib.sha256(master.tobytes()).hexdigest(), beat_grid_jumps=0)



def sound_design(ff, out, sources):
    """Synthesize original stereo foley within each coordinate shot."""
    import numpy as np
    from showcase_cinema import FLOW
    records=[]
    for seconds in (15,75):
        path=out/f"{seconds}.wav"
        require(hashlib.sha256(path.read_bytes()).hexdigest()==WAV[seconds], "Unverified dry score")
        with wave.open(str(path),"rb") as handle:
            music=np.frombuffer(handle.readframes(seconds*F),dtype='<i2').reshape(-1,2)/32768.
        effects=np.zeros_like(music)
        for i,(start,end) in enumerate(FLOW):
            if start>=seconds:break
            key="V"+str(i+1)
            n=round((end-start)*F)
            require(key in sources, "Missing geometry")
            # Smooth attack and release. Two decorrelated filtered water textures
            # surround a tuned glass partial that blooms at the contact event.
            rng=np.random.default_rng(8200+i)
            t=np.arange(n)/F
            hz=(146.832,220.,293.665,174.614,246.942,146.832)[i]
            centre=(.68,3.5,.53,.69,.57,.35)[i]
            if i!=1:centre*=end-start
            pulse=np.exp(-((t-centre)/.46)**2)
            wavelet=np.sin(2*np.pi*hz*t+.38*np.sin(2.1*t))
            bed=np.empty((n,2))
            for ch in (0,1):
                white=rng.normal(0,1,n)
                air=np.convolve(white,np.hanning(31)/15,"same")-np.convolve(white,np.hanning(173)/86,"same")
                harmonic=np.sin(2*np.pi*(hz*4.01+ch*.5)*t+.18*ch)
                bed[:,ch]=(.22+.55*pulse)*harmonic+.67*wavelet+.33*np.sin(2*np.pi*hz*1.5*t+ch*.41)+air*(1.35+.62*np.sin(2*t+ch))
            raw=bed.astype("<f4").tobytes()
            edge=np.arange(n)
            env=np.sin(np.minimum(1,edge/(.38*F))*np.pi/2)**2*np.sin(np.minimum(1,(n-1-edge)/(.61*F))*np.pi/2)**2
            bed*=env[:,None]
            gain=10**((-34,-33,-34,-35,-34,-34)[i]/20)/np.sqrt((bed**2).mean())
            bed*=gain
            require(np.isfinite(bed).all() and np.max(np.abs(bed))<.16 and -36<=10*np.log10((bed**2).mean())<=-32,"Foley envelope")
            begin=round(start*F)
            effects[begin:begin+len(bed)]=bed
            if seconds==75:
                records.append(dict(shot=key,start=start,end=end,source="procedural-stereo",source_in=0,source_pcm_sha256=hashlib.sha256(raw).hexdigest(),
                                    gain_db=round(20*math.log10(gain),3),effect_rms_dbfs=round(10*math.log10((bed**2).mean()),3)))
        combined=.97*music+effects
        # C1-continuous soft ceiling with enough intersample headroom for AAC.
        amp=np.abs(combined)
        bounded=np.where(amp<.60,combined,np.sign(combined)*(.60+.145*np.tanh((amp-.60)/.145)))
        samples=np.rint(bounded*32767).astype("<i2")
        wav(path,samples)
        wav(out/f"effects_{seconds}.wav",np.rint(effects*32767).astype("<i2"))
        require(beat_grid_jumps(samples.tobytes())==0,"Abrupt cut in FX bus")
    return records


if __name__ == "__main__":
    import asyncio
    parser = argparse.ArgumentParser(description="Record new takes in a new directory for separate audition.")
    parser.add_argument("--record-to", type=Path, required=True)
    asyncio.run(record(parser.parse_args().record_to))
