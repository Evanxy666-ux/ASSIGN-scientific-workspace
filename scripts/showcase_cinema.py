"""Offline 1080p60 compositor. Only signed export plates and exact Flow job files are accepted."""
from pathlib import Path
from functools import lru_cache
import os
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
 (15, "directory", "01   /   DIRECTORY", "跨靶点研究", "4 targets", ["ROR1    P2Y14R", "ADRB2    CA2"]),
 (18.25, "cases", "01   /   WORKSPACE", "一个工作台", "ASSIGN", ["从案例到独立研究", "保留证据与出处"]),
 (20.75, "pipeline", "01   /   WORKFLOW", "六步科研路径", "P2Y14R", ["人源受体   ·   Q15391", "全长构建体   1–338", "按导出证据计数"]),
 (24, "V3"),
 (27, "screening", "01   /   IDENTITY", "分子身份核验", "14 → 13", ["RDKit 规范化与去重", "立体化学单独核验"]),
 (29.3, "literature", "02   /   LITERATURE", "文献先导物", "PPTN", ["既有先导物作为参照", "结构与来源一并保留"]),
 (31.25, "reference", "02   /   CRYO-EM", "实验结构锚点", "PDB 9J0I", ["冷冻电镜   ·   2.76 Å", "参考配体   UGA"]),
 (34, "V4"),
 (37.7, "wizard", "03   /   FULL D2", "云端结构预测", "64 / 64", ["主靶 5 个计算重复", "脱靶窗口各 3 个", "不代表生物学重复"]),
 (40.1, "pose", "03   /   BOLTZ-2", "预测构象", "89380218", ["预测 IC50-like 中位数", "11.6526 nM", "计算估计，待实验验证"]),
 (42, "figure5", "03   /   CONSENSUS", "五次计算重复", "25", ["母体多数共识残基", "图示跨分子高频 24 位", "4.0 Å 重原子距离"]),
 (44, "prediction", "03   /   POCKET", "参考口袋重叠", "0.5714", ["Jaccard   ·   9J0I", "几何接触分析", "PLIP 未登记"]),
 (46, "V5"),
 (49.5, "fishing", "04   /   DRUGCLIP", "探索性脱靶假说", "100 → 85", ["口袋去重至 85 个蛋白", "3 个多结构域窗口", "母体   89380218"]),
 (52, "figure7", "05   /   SYNCRAFT", "批量分子改构", "38 → 12", ["38 个设计槽位", "12 个通过三维质检", "8 个进入二轮复算"]),
 (54, "admet", "05   /   PROPERTIES", "横向性质对比", "41", ["本地 ADMET 预测端点", "逐分子记录结果"]),
 (56, "library", "06   /   REPORTS", "统一报告中心", "ZH / EN", ["两份确定性手稿", "逐项核验来源哈希"]),
 (59, "reports", "06   /   MANUSCRIPT", "双语研究手稿", "32 pages", ["每份 32 页", "图、表与证据就近编排"]),
 (61, "gallery", "06   /   FIGURES", "七张科研主图", "01 — 07", ["从结构预测到改构", "保留样本与方法边界"]),
 (64, "table", "06   /   TABLE 1", "实验提名与对照", "18", ["列证据并列对照", "提名仍待实验验证"]),
 (65.5, "appendix", "06   /   TABLE S1", "逐项追溯", "SHA-256", ["附录表 S1", "逐文件校验摘要"]),
 (67, "V6")
]


@lru_cache(maxsize=36)
def font(size,face):
    return ImageFont.truetype(str(FONT / face),size)


def line(d,xy,text,size,fill=WHITE,face="msyh.ttc",bound=1830):
    f=font(size,face)
    x,y=xy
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
    line(d,(82,414),head,50,WHITE,"msyhbd.ttc",565)
    line(d,(80,515),value,85 if len(value)<9 else 72,GOLD,"seguisb.ttf",566)
    for i,subtitle in enumerate(lines):
        line(d,(86,661+57*i),subtitle,30,PALE,"msyh.ttc",569)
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
        line(d,(100,766),"计算驱动 · 待实验验证",38,GOLD,"msyhbd.ttc")
        line(d,(101,845),"计算探针     89380218-R5    /    89380218-SC1",27,WHITE)
        line(d,(101,942),"SHA-256     /     全链路可审计",24,MINT)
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

def verify_jobs(ledger_path):
    """Keep private job identities and absolute media paths out of release metadata."""
    log=json.loads(ledger_path.read_bytes())
    rows=log["calls"]
    check(log["accountId"]=="antigravity" and len(rows)==log["cumulative_calls"]<=12,"Account or credit ledger mismatch")
    unique=set()
    for row in rows:
        p=row["params"]
        check(p["accountId"]==row["accountId"]=="antigravity" and p["confirmCreditSpend"] is True
              and p["outputs"]==1 and p["download"] and p["aspectRatio"]=="16:9" and p["upscale"]=="none"
              and p["prompt"]==row["prompt"] and p["model"]==row["model"], "Unauthorised generation parameters")
        check(row["jobId"] and row["jobId"] not in unique, "Missing or repeated Flow identity")
        unique.add(row["jobId"])
    selected={}
    for item in rows:
        if item.get("status") not in ("completed","downloaded","complete","succeeded"):continue
        path=Path(item["local_path"])
        check(path.resolve()==path and path.is_relative_to(ledger_path.parent/"veo_raw") and path.is_file()
              and path.stat().st_nlink==1 and item["jobId"] in path.name,"Source job identity mismatch")
        with path.open("rb") as fh:
            check(hashlib.file_digest(fh,"sha256").hexdigest()==item["sha256"],"Changed motion source")
        check(item["has_audio"] and item["duration"]>=7.95 and item["width"]>=1280
              and item["height"]>=720,"Missing picture or native effects")
        selected[item["params"]["fileName"]]=path
    check(set(selected)>=set("V"+str(n) for n in range(1,7)),"Six exact downloaded Flow assets required")
    return selected


def source_in(key):
    start,end=FLOW[int(key[1:])-1]
    # The final convergence occurs in the last two seconds of V4.
    return 3.95 if key=="V4" else max(0,(8-(end-start))/2)


def contact_lights(frame,t,move):
    """Concept art only. Three glints track the illustrated atom and rim at 11 s."""
    if not 10.57<t<12.3:
        return
    power=ease((t-10.57)/.43)*ease((12.3-t)/1.3)
    x=409+(t-10.57)*5.0
    beams=[((x-35,219),(328,202)),((x+14,259),(438,334)),((x+26,195),(477,132))]
    # Tracked coordinates use the 864-wide reference proxy before the lens move.
    def xy(point):
        u,v=move@np.array([point[0]*W/864,point[1]*W/864,1.])
        return round(u)-800,round(v)-160
    light=np.zeros((700,700,3),np.uint8)
    for a,b in beams:
        p,q=xy(a),xy(b)
        cv2.line(light,p,q,(90,193,253),2,cv2.LINE_AA)
        cv2.circle(light,q,5,(175,241,255),-1,cv2.LINE_AA)
    halo=cv2.GaussianBlur(light,(35,35),6)
    cv2.addWeighted(light,.95,halo,2.1,0,dst=light)
    region=frame[160:860,800:1500]
    cv2.addWeighted(region,1.,light,power,0,dst=region)


@lru_cache(maxsize=1)
def concept_credit():
    im=Image.new("RGBA",(W,H))
    d=ImageDraw.Draw(im)
    d.rounded_rectangle((1555,55,1844,109),27,fill=(3,20,28,190))
    line(d,(1577,70),"分子示意   /   CONCEPT",22,WHITE)
    return np.asarray(im)


def native_frames(ff, source, count, key):
    offset=source_in(key)
    graph="framerate=fps=60:interp_start=0:interp_end=255:scene=100,scale=1920:1080:flags=lanczos,tpad=stop_mode=clone:stop_duration=0.1"
    command=[ff,"-nostdin","-loglevel","error","-ss",str(offset),"-i",str(source),"-an","-vf",graph,
             "-frames:v",str(count),"-pix_fmt","bgr24","-f","rawvideo","-"]
    with subprocess.Popen(command,stdout=subprocess.PIPE) as decoder:
        for _ in range(count):
            frame=decoder.stdout.read(W*H*3)
            check(len(frame)==W*H*3,"Short cinematic shot")
            yield np.frombuffer(frame,np.uint8).reshape(H,W,3)
        check(decoder.wait()==0,"Source decode failed")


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
                zoom=1.003+(.017 if is_motion else .028)*step
                move=cv2.getRotationMatrix2D((1030,510),0,zoom)
                if key=="V2":
                    move[0,2]+=270*ease((t-7.5)/3.4)
                frame=cv2.warpAffine(src,move,(W,H),flags=cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)
                if key=="V2":
                    contact_lights(frame,t,move)
                if key in ("V2","V6"):
                    opacity=ease((t-10.46)/.54 if key=="V2" else (t-67.5)/1.3)
                    if opacity:
                        graded=cv2.add(cv2.multiply(frame,shade,dtype=cv2.CV_32F),dark)
                        cv2.addWeighted(frame,1-opacity,graded,opacity,0,dst=frame,dtype=cv2.CV_8U)
                        overlay(frame,slate[key=="V6"],opacity)
                if is_motion:
                    overlay(frame,concept_credit(),.92)
                if not is_motion:
                    cv2.line(frame,(86,1028),(1832,1028),(70,76,46),1,cv2.LINE_AA)
                    cv2.line(frame,(86,1028),(86+int(1746*t/75),1028),(177,210,70),2,cv2.LINE_AA)
                if last is not None and i<15:
                    # A quarter-second optical dissolve, without a dip to black.
                    strength=ease((i+1)/15)
                    cv2.addWeighted(frame,strength,last,1-strength,0,dst=frame)
                if clock==819:cv2.imwrite(str(out/"ASSIGN_v0.8.1_Poster_1080p.png"),frame)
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
