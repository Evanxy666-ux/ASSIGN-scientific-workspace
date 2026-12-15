"""Validate UI receipts and cut recorded waits only. Run with the isolated media Python."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import zipfile

OUT=Path("D:/ASSIGN/exports/v080-full-loop-recording")
FINAL="ASSIGN_v0.8.0_P2Y14R_Real_Chrome_Full_Loop_Walkthrough_1080p.mp4"
FPS=25


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def validate(state, out):
    require(state["complete"] and not state.get("pending") and state["notice"],"Incomplete timeline")
    plans=state["plans"]
    require(len(plans)==5 and sorted(p["count"] for p in plans.values())==[3,3,3,15,40],"Wrong plan scopes")
    require(plans["round2"]["frozen_msa_sha256"]==plans["primary"]["frozen_msa_sha256"]
            and plans["round2"]["construct_id"]==plans["primary"]["construct_id"],"Primary input changed")
    jobs=[]
    for plan in plans.values():
        require(plan["count"]==len(plan["jobs"]),"Missing output")
        expected=[17,29,43] if plan["count"]==3 else [17,29,43,53,71]
        cells={(j["molecule"],j["seed"]) for j in plan["jobs"]}
        require(len(cells)==plan["count"] and cells=={(m,s) for m,_ in cells for s in expected},"Incomplete seed grid")
        jobs.extend(plan["jobs"])
    for key in ("id","run","analysis"):
        require(len({j[key] for j in jobs if j.get(key)})==64,"Missing or duplicated "+key)
    c=state["campaign"]
    require(36<=c["done"]<=40 and c["geometry"]==c["admet"]>=8 and len(set(c["top8"]))==8,"Incomplete selection")
    for locale in ("zh","en"):
        report=state["reports"][locale]
        for ext in ("pdf","html","zip"):
            require(sha(out/(locale+"."+ext))==report["exports"][ext],"Export hash changed")
        with zipfile.ZipFile(out/(locale+".zip")) as z:
            meta=json.loads(z.read("manifest.json"))
            require(meta["snapshot_sha256"]==report["snapshot_sha256"],"Snapshot drift")
            for name,expected in meta["files"].items():
                require(hashlib.sha256(z.read(name)).hexdigest()==expected,"Bundle member drift")
            for ext in ("pdf","html"):
                require(z.read("report."+ext)==(out/(locale+"."+ext)).read_bytes(),"Export drift")


def ranges(part,duration):
    require(re.fullmatch(r"raw_segments/seg_\d{3,5}\.webm",part["source"]),"Unexpected capture name")
    require(abs(part["end"]/1000-duration)<2,"Timeline clock diverged")
    cursor=0.
    for each in part["waits"]:
        kind=each["kind"]
        lo,hi=each["start"]/1000,each["end"]/1000
        require(kind in ("gpu","campaign") and cursor<=lo<=hi<=duration+.5,"Invalid wait")
        require(not any(lo<ev["at"]/1000<hi for ev in part["events"]),"Manual action inside accelerated interval")
        if hi-lo<4:
            continue
        # Keep extra frames around approval, progress changes and the final receipt.
        lo+=.75
        hi-=.75
        yield cursor,lo,None
        yield lo,hi,kind
        cursor=hi
    if cursor<duration:
        yield cursor,duration,None


def choose_rate(manual,waiting):
    require(waiting>0 and manual<390,"No legal timelapse")
    speed=min(30.,max(15.,waiting/max(1,315-manual)))
    require(240<=manual+waiting/speed<=390,"Timing outside approved range; review actual footage")
    return speed


def ff(*args):
    import imageio_ffmpeg
    proc=subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(),"-hide_banner","-nostdin",*map(str,args)],
                        stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    return proc.returncode,proc.stderr.decode("utf-8","replace")


def duration(path):
    _,info=ff("-i",path)
    match=re.search(r"Duration: (\d+):(\d+):([\d.]+)",info)
    require(match and re.search(r"Video: .*1920x1080",info),"Invalid resolution or missing duration")
    return 3600*int(match[1])+60*int(match[2])+float(match[3])


def encode(src,dst,filters,offset=None,span=None):
    seek=[] if offset is None else ["-ss",f"{offset:.6f}"]
    trim=[] if span is None else ["-t",f"{span:.6f}"]
    dst.parent.mkdir(parents=True,exist_ok=True)
    tmp=dst.with_suffix(".working.mp4")
    code,_=ff("-y",*seek,*trim,"-i",src,"-vf",filters,"-an","-c:v","libx264","-threads","6","-preset","veryfast",
              "-crf","16","-pix_fmt","yuv420p","-movflags","+faststart",tmp)
    require(code==0,"Frame encoding failed")
    tmp.replace(dst)


def filtering(kind,rate):
    if kind is None:
        return f"setpts=PTS-STARTPTS,fps={FPS}"
    label="云端双卡 Full D2" if kind=="gpu" else "SynCraft 批量计算"
    timer=(r"%{eif\:floor(t*RATE/60)\:d\:2}\:%{eif\:mod(floor(t*RATE)\,60)\:d\:2}").replace("RATE",f"{rate:.7f}")
    return (f"settb=AVTB,setpts=(PTS-STARTPTS)/{rate:.7f},fps={FPS},"
            r"drawtext=fontfile='C\:/Windows/Fonts/msyh.ttc':"
            f"text='{label} · {rate:.2f}×   真实耗时 {timer}':fontsize=24:fontcolor=white:"
            "box=1:boxcolor=0x0b2936@0.92:boxborderw=16:x=w-tw-42:y=38")


def main(out=OUT):
    timeline=out/"action_timeline.json"
    state=json.loads(timeline.read_bytes())
    validate(state,out)
    clips=[]
    raw={}
    for part in state["parts"]:
        require(re.fullmatch(r"raw_segments/seg_\d{3,5}\.webm",part["source"]),"Missing capture")
        src=out/part["source"]
        require(src.resolve().is_relative_to(out.resolve()),"Invalid source")
        seconds=duration(src)
        original=src.with_suffix(".mp4")
        encode(src,original,f"fps={FPS}")
        require(abs(duration(original)-seconds)<.25,"Capture truncated")
        raw[original.name]={"sha256":sha(original),"capture_sha256":sha(src),"seconds":seconds}
        clips.extend((src,a,b,k) for a,b,k in ranges(part,seconds))
    manual=sum(b-a for _,a,b,k in clips if k is None)
    waiting=sum(b-a for _,a,b,k in clips if k)
    rate=choose_rate(manual,waiting)
    edit=out/"edit"
    filenames=[]
    for i,(src,a,b,k) in enumerate(clips):
        name=f"clip_{i:03}.mp4"
        encode(src,edit/name,filtering(k,rate),a,b-a)
        filenames.append("file '"+name+"'")
    index=edit/"edits.ffconcat"
    index.write_bytes(("\n".join(filenames)+"\n").encode())
    video=out/FINAL
    code,_=ff("-y","-f","concat","-safe","1","-i",index,"-c","copy","-movflags","+faststart",video)
    require(code==0,"Assembly failed")
    seconds=duration(video)
    require(240<=seconds<=390 and abs(seconds-manual-waiting/rate)<1.4,"Check cut durations")
    code,check=ff("-v","info","-i",video,"-vf","blackdetect=d=0.5:pix_th=0.04","-f","null","-")
    require(code==0 and "black_start" not in check,"Inspect long black frame")
    receipt={k:v for k,v in state.items() if k!="parts"}
    receipt.update(raw_segments=raw,action_timeline_sha256=sha(timeline),manual_seconds=manual,manual_speed=1,
                   accelerated_seconds_original=waiting,wait_speed=rate,walkthrough=dict(file=FINAL,seconds=seconds,sha256=sha(video)))
    (out/"FULL_LOOP_RECEIPT.json").write_bytes(json.dumps(receipt,indent=2,ensure_ascii=False).encode())
    print(state["notice"])


if __name__=="__main__":
    main()
