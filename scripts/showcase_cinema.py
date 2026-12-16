"""Offline 1080p60 compositor. Only verified English plates and coordinate-derived frames are accepted."""
from pathlib import Path
from functools import lru_cache
import os
import re
import json
import math
import hashlib
import subprocess

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from showcase_evidence import check, PINS, STUDY

W, H, FPS = 1920, 1080, 60
FONT = Path(os.environ["WINDIR"]) / "Fonts"
MINT, WHITE, GOLD, PALE = "#6dead3", "#f2faf7", "#efb759", "#bdd4d6"
TITLE = "ASSIGN: Agent-aSsisted, Structure-Informed and reference-Guided computational screeNing of small molecules"
FLOW = [(0,7.5), (7.5,15), (24,27), (34,37.7), (46,49.5), (67,75)]
# The left rail is legible at 720p. Each caption refers to the source immediately beside it.
EDIT = [
 (0, "V1"), (7.5, "V2"),
 (15, "directory", "01   /   DIRECTORY", "Multi-Target Hub", "4 targets", ["ROR1    P2Y14R", "ADRB2    CA2"]),
 (18.25, "cases", "01   /   WORKSPACE", "Unified Platform", "ASSIGN", ["From curated cases to studies", "Full provenance preserved"]),
 (20.75, "pipeline", "01   /   WORKFLOW", "Six-Step Pipeline", "P2Y14R", ["Human receptor  ·  Q15391", "Full-length construct  1–338", "Verified exported evidence"]),
 (24, "V3"),
 (27, "screening", "01   /   IDENTITY", "Identity & Stereo QC", "14 → 13", ["RDKit canonical deduplication", "Explicit stereocenter audit"]),
 (29.3, "literature", "02   /   LITERATURE", "Reference Antagonist", "PPTN", ["Known P2Y14R lead benchmark", "Structure & source linked"]),
 (31.25, "reference", "02   /   CRYO-EM", "Structural Anchor", "PDB 9J0I", ["Cryo-EM reference  ·  2.76 Å", "Bound ligand  UGA (R401)"]),
 (34, "V4"),
 (37.7, "wizard", "03   /   FULL D2", "Multi-Seed Boltz-2", "64 / 64", ["5 seeds per primary ligand", "3 seeds per off-target window", "Computational repeats only"]),
 (40.1, "pose", "03   /   BOLTZ-2", "Predicted Complex", "89380218", ["Median predicted IC50-like", "11.6526 nM", "Pending experimental assay"]),
 (42, "figure5", "03   /   CONSENSUS", "Five-Seed Consensus", "25", ["25 parent consensus residues", "Top 24 cross-ligand sites shown", "4.0 Å heavy-atom cutoff"]),
 (44, "prediction", "03   /   POCKET", "Pocket Overlap", "0.5714", ["Jaccard overlap  ·  PDB 9J0I", "4.0 Å geometric contact set", "PLIP unregistered in run"]),
 (46, "V5"),
 (49.5, "fishing", "04   /   DRUGCLIP", "Off-Target Hypotheses", "100 → 85", ["Deduplicated to 85 proteins", "3 multi-domain windows", "Parent scaffold  89380218"]),
 (52, "figure7", "05   /   SYNCRAFT", "Bioisosteric Editing", "38 → 12", ["38 structured design slots", "12 pass 3D geometry QC", "8 enter round-2 Boltz-2"]),
 (54, "admet", "05   /   PROPERTIES", "Property Trade-Offs", "41", ["41 local ADMET endpoints", "Recorded per derivative"]),
 (56, "library", "06   /   REPORTS", "Single Report Centre", "EN / ZH", ["Deterministic manuscripts", "Hash-verified source lock"]),
 (59, "reports", "06   /   MANUSCRIPT", "Peer-Review Report", "32 pages", ["32 pages per language", "Inline figures, tables & limits"]),
 (61, "gallery", "06   /   FIGURES", "Seven Main Figures", "01 — 07", ["Screening to R-group editing", "Explicit sample & method bounds"]),
 (64, "table", "06   /   TABLE 1", "Probe Nominations", "18", ["18-column evidence matrix", "Pending experimental testing"]),
 (65.5, "appendix", "06   /   TABLE S1", "Audit Provenance", "SHA-256", ["Supplementary Table S1", "Per-artifact digest ledger"]),
 (67, "V6")
]


@lru_cache(maxsize=36)
def font(size,face):
    return ImageFont.truetype(str(FONT / face),size)


def line(d,xy,text,size,fill=WHITE,face="segoeui.ttf",bound=1830):
    check(not re.search(r"[\u3400-\u9fff\uf900-\ufaff]",text),"Unexpected CJK in caption")
    x,y=xy
    while size>21 and d.textlength(text,font=font(size,face))>bound-x-6:
        size-=1
    f=font(size,face)
    box=d.textbbox((x,y),text,font=f,anchor="lt")
    check(box[2]<bound and box[3]<H, "Text overflow: "+text)
    d.text((x,y),text,fill=fill,font=f,anchor="lt")


def ease(p):
    return (1-math.cos(math.pi*max(0.,min(1.,p))))*.5


def bgr(image):
    return cv2.cvtColor(np.asarray(image.convert("RGB")),cv2.COLOR_RGB2BGR)


def read_plate(folder, key):
    with Image.open(folder/(key+".png")) as im:
        check(im.size==(3840,2160),"Unexpected capture dimensions")
        return im.convert("RGB")


def fitted(folder, key):
    im=read_plate(folder,key)
    if key in ("pose","figure5","figure7","literature","wizard","reports"):
        # Use a bounded macro view for plates with excess margins.
        margin={"pose":.19,"wizard":.19,"figure5":.125,"figure7":.125,"literature":.18,"reports":.085}[key]
        im=im.crop((round(im.width*margin),0,round(im.width*(1-margin)),im.height))
    return im


def gallery(folder):
    # Seven intact small multiples, retaining their real ordinal identifiers.
    out=Image.new("RGB",(2460,1450),"#12333c")
    for i in range(7):
        image=read_plate(folder,"figure"+str(i+1)).crop((512,52,3328,2108))
        image.thumbnail((600,614),Image.Resampling.LANCZOS)
        x=(i%4)*610+15 if i<4 else (i-4)*610+320
        y=180+(i//4)*553
        out.paste(image,(x,y))
    return out


@lru_cache(maxsize=1)
def backdrop():
    y,x=np.ogrid[:H,:W]
    light=np.exp(-((x-1450)**2+(y-370)**2)/625000.)
    glow=np.exp(-((x-360)**2+(y-1080)**2)/170000.)
    rgb=np.stack([7+10*light+2*glow,24+36*light+15*glow,33+40*light+13*glow],axis=-1)
    image=Image.fromarray(rgb.astype("uint8"))
    draw=ImageDraw.Draw(image)
    for r in range(670,920,22):
        draw.arc((1590-r,-350-r,1590+r,-350+r),55,170,fill="#1c4049",width=1)
    return image


def spread(folder,row):
    t,key,kicker,head,value,lines=row
    bg=backdrop().copy()
    d=ImageDraw.Draw(bg)
    line(d,(86,78),"A S S I G N",29,WHITE,"seguisb.ttf")
    line(d,(86,312),kicker,24,MINT,"seguisb.ttf",566)
    d.rectangle((86,370,139,374),fill=GOLD)
    line(d,(82,414),head,50,WHITE,"seguisb.ttf",565)
    line(d,(80,515),value,85 if len(value)<9 else 72,GOLD,"seguisb.ttf",566)
    for i,subtitle in enumerate(lines):
        line(d,(86,661+57*i),subtitle,30,PALE,"segoeui.ttf",569)
    line(d,(86,975),"P2Y14R    /    RESEARCH WORKSPACE",20,PALE,"seguisb.ttf")
    im=gallery(folder) if key=="gallery" else fitted(folder,key)
    im.thumbnail((1275,816),Image.Resampling.LANCZOS)
    x=1209-im.width//2
    y=532-im.height//2
    mask=Image.new("L",im.size,0)
    ImageDraw.Draw(mask).rounded_rectangle((0,0,im.width-1,im.height-1),21,fill=255)
    shadow=Image.new("L",bg.size)
    shadow.paste(mask,(x,y+24))
    bg.paste((1,9,14),(0,0,W,H),shadow.filter(ImageFilter.GaussianBlur(31)).point(lambda v:int(v*.65)))
    bg.paste(im,(x,y),mask)
    d.rounded_rectangle((x-2,y-2,x+im.width+1,y+im.height+1),22,outline="#60938d",width=2)
    return bgr(bg)


def lettering(last):
    im=Image.new("RGBA",(W,H))
    d=ImageDraw.Draw(im)
    line(d,(100,224 if last else 290),"S T R U C T U R A L    D I S C O V E R Y",24,MINT,"seguisb.ttf")
    line(d,(86,296 if last else 362),"ASSIGN",155,WHITE,"seguisb.ttf")
    y=488 if last else 554
    d.rectangle((100,y,165,y+4),fill=GOLD)
    lines=["ASSIGN: Agent-aSsisted, Structure-Informed","and reference-Guided computational","screeNing of small molecules"]
    check(" ".join(lines)==TITLE,"Title changed")
    for i,part in enumerate(lines):
        line(d,(100,y+47+51*i),part,35,WHITE,"georgia.ttf")
    if last:
        line(d,(100,766),"COMPUTATIONAL PROBES  ·  PENDING EXPERIMENTAL VALIDATION",27,GOLD,"seguisb.ttf",937)
        line(d,(101,845),"Nominated Probes     89380218-R5    /    89380218-SC1",27,WHITE)
        line(d,(101,942),"SHA-256     /     END-TO-END AUDITABLE PROVENANCE",24,MINT)
    return np.asarray(im)


def overlay(frame,layer,opacity):
    if opacity<=0:return
    # Premultiply just the active bounds, keeping untouched pixels in native colour.
    alpha=layer[:,:,:3].copy()
    mask=layer[:,:,3]
    x,y,w,h=cv2.boundingRect(mask)
    dst=frame[y:y+h,x:x+w]
    a=mask[y:y+h,x:x+w,None].astype(np.float32)*(opacity/255.)
    dst[:]=np.rint(dst*(1-a)+alpha[y:y+h,x:x+w,::-1]*a).astype("uint8")

BADGES = ["CRYO-EM REFERENCE   ·   PDB 9J0I (2.76 Å)","BOLTZ-2 PREDICTED POSE   ·   PENDING VALIDATION","CRYO-EM ANCHOR   ·   PDB 9J0I   /   RDKIT 3D QC","BOLTZ-2 5-SEED ENSEMBLE   ·   PREDICTED POSES","SYNCRAFT BIOISOSTERIC EDIT   ·   89380218 → R5","NOMINATED PROBE COMPLEX   ·   PENDING VALIDATION"]
NOTES = [
    "P2Y14R   /   CHAIN R     ·     SCHEMATIC BILAYER",
    "89380218     /     POLAR CONTACTS  ≤  4.0 Å",
    "UGA R401    /    C4D (R)     ·     EMD-61055    /    0.36",
    "25 CONSENSUS SITES    /    4.0 Å     ·     COMPUTATIONAL REPEATS",
    "AROMATIC C–H  →  N     /     STEREOCENTRE (S) RETAINED",
    "",
]


def digest(path):
    with path.open("rb") as fh:
        return hashlib.file_digest(fh,"sha256").hexdigest()


def verify_jobs(ledger_path):
    qa=ledger_path.parent
    src=qa/"structures"
    log=json.loads(ledger_path.read_bytes())
    calls=log["calls"]
    check(log["accountId"]=="antigravity" and len(calls)==log["cumulative_calls"]<=6,"Flow cap")
    check({r["shot"] for r in calls}=={"V1","V2","V6"},"Reference-guided attempts")
    for row in calls:
        args=row["params"]
        ref=src/(row["shot"]+"-reference.png")
        check(args["accountId"]==row["accountId"]=="antigravity" and args["confirmCreditSpend"] is True
              and args["aspectRatio"]=="16:9" and args["outputs"]==1 and args["download"]
              and args["upscale"]=="none" and list(map(Path,args["referenceFiles"]))==[ref]
              and ref.resolve()==ref and row["reference_sha256"]==digest(ref), "Unverified reference")
        with Image.open(ref) as im:
            check(im.size==(3840,2160),"Reference must be 4K")
    review=json.loads((qa/"scientific_shot_ledger.json").read_bytes())
    source=json.loads((src/"provenance.json").read_bytes())
    check(source["study"]==STUDY and source["exports"]==PINS and review["source"]==source,"Source lock")
    check(review["flow_sha256"]==digest(ledger_path),"Flow ledger changed")
    geometry=digest(src/"geometry.json")
    selected={}
    for i,(start,end) in enumerate(FLOW):
        key="V"+str(i+1)
        row=review["shots"][key]
        meta=json.loads((src/(key+"-frames.json")).read_bytes())
        path=src/(key+".mjpg")
        check(meta["frames"]==round((end-start)*FPS) and meta["fps"]==60 and meta["sampling"]==[3840,2160]
              and meta["output"]==[1920,1080] and meta["geometry"]==geometry
              and meta["code"]==digest(Path(__file__).with_name("showcase_molecule.mjs"))
              and row["render"]==meta and row["mode"]=="deterministic_3d_coordinates", "Shot source mismatch")
        check(path.resolve()==path and path.stat().st_nlink==1 and digest(path)==meta["sha256"],"Changed shot")
        selected[key]=path
    return selected


@lru_cache(maxsize=6)
def credit(key):
    im=Image.new("RGBA",(W,H))
    d=ImageDraw.Draw(im)
    i=int(key[1:])-1
    label=BADGES[i]
    left=round(1844-d.textlength(label,font=font(22,"seguisb.ttf"))-50)
    d.rounded_rectangle((left,55,1844,109),27,fill=(3,20,28,222),outline=(104,212,192,139),width=1)
    line(d,(left+24,71),label,22,WHITE,"seguisb.ttf",1840)
    if NOTES[i]:
        label=NOTES[i]
        width=round(d.textlength(label,font=font(21,"seguisb.ttf")))
        d.rounded_rectangle((76,968,122+width,1022),13,fill=(3,20,28,216))
        line(d,(99,984),label,21,MINT,"seguisb.ttf")
    return np.asarray(im)


def native_frames(ff, source, count, key):
    # One independent supersampled WebGL draw per frame, no synthetic interpolation.
    movie=cv2.VideoCapture(str(source),cv2.CAP_FFMPEG)
    try:
        for _ in range(count):
            ok,frame=movie.read()
            check(ok and frame.shape==(H,W,3),"Bad molecular frame "+key)
            yield frame
        check(not movie.read()[0],"Excess molecular frames")
    finally:
        movie.release()


def compose(ff,folder,selected,out):
    cv2.setNumThreads(4)
    slate=lettering(False),lettering(True)
    grad=np.clip((np.arange(W,dtype=np.float32)-480)/840,0,1)
    grad=(.18+.82*(grad*grad*(3-2*grad))).reshape(1,W,1)
    shade=np.broadcast_to(grad,(H,W,3)).copy()
    dark=np.zeros((H,W,3),np.float32)
    dark[:]=[27,19,4]
    last=None
    clock=0
    with subprocess.Popen([ff,"-nostdin","-loglevel","error","-y","-f","rawvideo","-pix_fmt","bgr24","-s","1920x1080",
                           "-framerate","60","-i","-","-an","-c:v","libx264","-g","30","-keyint_min","15","-preset","medium","-crf","16",
                           "-pix_fmt","yuv420p","-threads","8","-movflags","+faststart",str(out/"picture.mp4")],stdin=subprocess.PIPE) as encoder:
        for j,row in enumerate(EDIT):
            start,key=row[:2]
            stop=EDIT[j+1][0] if j+1<len(EDIT) else 75
            count=round((stop-start)*FPS)
            check(clock==round(start*FPS),"Edit timebase")
            is_motion=key.startswith("V")
            scene=native_frames(ff,selected[key],count,key) if is_motion else None
            flat=None if is_motion else spread(folder,row)
            print("Shot",key,start,stop,flush=True)
            for i in range(count):
                t=clock/FPS
                src=next(scene) if scene else flat
                step=i/max(1,count-1)
                if is_motion:
                    frame=src
                else:
                    move=cv2.getRotationMatrix2D((1030,510),0,1.003+.028*step)
                    frame=cv2.warpAffine(src,move,(W,H),flags=cv2.INTER_LINEAR,borderMode=cv2.BORDER_REFLECT)
                if key in ("V2","V6"):
                    opacity=ease((t-10.46)/.54 if key=="V2" else (t-67.5)/1.3)
                    if opacity:
                        graded=cv2.add(cv2.multiply(frame,shade,dtype=cv2.CV_32F),dark)
                        cv2.addWeighted(frame,1-opacity,graded,opacity,0,dst=frame,dtype=cv2.CV_8U)
                        overlay(frame,slate[key=="V6"],opacity)
                if is_motion:
                    overlay(frame,credit(key),1.0)
                if not is_motion:
                    cv2.line(frame,(86,1028),(1832,1028),(70,76,46),1,cv2.LINE_AA)
                    cv2.line(frame,(86,1028),(86+int(1746*t/75),1028),(177,210,70),2,cv2.LINE_AA)
                if last is not None and i<15:
                    # A quarter-second optical dissolve, without a dip to black.
                    strength=ease((i+1)/15)
                    cv2.addWeighted(frame,strength,last,1-strength,0,dst=frame)
                if clock==819:cv2.imwrite(str(out/"ASSIGN_v0.8.2_Poster_1080p.png"),frame)
                encoder.stdin.write(memoryview(frame))
                clock+=1
            if scene:check(next(scene,None) is None,"Excess frame")
            last=frame
        encoder.stdin.close()
        check(encoder.wait()==0 and clock==4500,"Picture encoder failed")
    # Avoid a cut on a non-keyframe by copying the opening via a separate CRF-16 encode when needed.
    subprocess.run([ff,"-y","-nostdin","-loglevel","error","-i",out/"picture.mp4","-frames:v","900",
                    "-pix_fmt","yuv420p","-c:v","libx264","-g","30","-keyint_min","15","-crf","16","-preset","medium","-movflags","+faststart",out/"opening.mp4"],check=True)


def contacts(movie,out):
    cv2.setNumThreads(3)
    view=cv2.VideoCapture(str(movie))
    sheet=np.zeros((6*224,4*384,3),np.uint8)
    try:
        for i,row in enumerate(EDIT):
            stop=EDIT[i+1][0] if i+1<len(EDIT) else 75
            t=row[0]+(stop-row[0])*.66
            view.set(cv2.CAP_PROP_POS_FRAMES,round(t*60))
            ok,frame=view.read()
            check(ok,"Keyframe decode failed")
            y,x=divmod(i,4)
            top,left=y*224,x*384
            sheet[top:top+213,left:left+380]=cv2.resize(frame,(380,213),interpolation=cv2.INTER_AREA)
            cv2.putText(sheet,f"{t:05.2f}   {row[1]}",(left+6,top+223),cv2.FONT_HERSHEY_SIMPLEX,.32,(207,235,226))
    finally:
        view.release()
    check(cv2.imwrite(str(out),sheet),"Review panel write failed")
