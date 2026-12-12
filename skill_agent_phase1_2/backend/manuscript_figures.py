"""Publication figures drawn only from the frozen study snapshot."""
import base64
import html
import json
import math
from collections import Counter
from xml.etree import ElementTree as ET
from .cpu_storage import get_blob

WIDTH,HEIGHT=1060,740
COLORS=("#166d73","#b45c32","#537298","#80709d","#467751")
MARK="Workflow Validation Fixture · Not Live Off-Target Evidence"


def text(x,y,value,size=16,color="#233b43",weight=400):
    return f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{color}" font-weight="{weight}">{html.escape(str(value))}</text>'


def rect(x,y,w,h,color):
    return f'<rect x="{x:.2f}" y="{y:.2f}" width="{max(w,0):.2f}" height="{max(h,0):.2f}" fill="{color}"/>'


def num(v):
    try:
        f=float(v)
        return f if math.isfinite(f) else None
    except (TypeError,ValueError):return None


def label(v):
    x=num(v)
    return "—" if x is None else f"{x:.3g}"


def panel(out,x,y,w,h,title):
    out.extend([rect(x,y,w,h,"#eff4f3"),text(x+14,y+26,title,18,"#244e54",650)])


def molcard(out,m,x,y,w,h):
    if m.get("edit_svg") or m.get("svg"):
        svg=ET.fromstring(m.get("edit_svg") or m["svg"])
        for k,v in (("x",x),("y",y),("width",w),("height",h-43)):
            svg.set(k,str(v))
        out.append(ET.tostring(svg,encoding="unicode"))
    out.extend([text(x,y+h-24,m["name"][:30],15),text(x,y+h-5,"MW "+label(m["properties"].get("MW"))+"   QED "+label(m["properties"].get("QED")),13)])


def bars(out,x,y,w,items,h,unit):
    if not items:
        out.append(text(x,y+30,"—",20));return
    vals=[num(v) for _,v in items]
    lo=min([0]+[v for v in vals if v is not None]);hi=max([0]+[v for v in vals if v is not None])
    span=hi-lo or 1;origin=x+w*(-lo)/span
    for i,((name,v),val) in enumerate(zip(items,vals)):
        at=y+i*h;out.append(text(x,at,name[:42],12))
        if val is not None:
            end=x+w*(val-lo)/span
            out.append(rect(min(origin,end),at+3,max(1,abs(end-origin)),max(3,min(h/3,10)),COLORS[i%len(COLORS)]))
        out.append(text(x+w+5,at+10,label(val)+unit,12))


def figure(s,n,locale,sid):
    en=locale=="en"
    t=lambda zh,eng: eng if en else zh
    titles=[t("虚拟筛选与参考先导物","Virtual screening and reference leads"),t("结构预测与口袋接触","Structure prediction and pocket contacts"),
            t("反钓选择性假设","Target-fishing hypotheses"),t("化学改构、二轮结合预测与 ADMET","Chemical editing, second-round predictions and ADMET")]
    caption=f"Figure {n}. "+titles[n-1]
    out=[f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}" font-family="Arial, Microsoft YaHei, sans-serif">',
         '<metadata>'+html.escape(json.dumps({"snapshot_sha256":sid,"figure":n,"locale":locale}))+'</metadata>',
         '<title>'+html.escape(caption)+'</title>',rect(0,0,WIDTH,HEIGHT,"#ffffff"),text(24,42,caption,28,"#184d55",700)]
    mols=s["molecules"];parents=[m for m in mols if m["role"]=="PARENT"];children=[m for m in mols if m["role"]=="DERIVATIVE"]
    if n==1:
        screen=next(iter(s["screens"]),{});rows=screen.get("rows") or []
        panel(out,24,68,425,315,t("A   化学身份与筛选 QC","A   Chemical identity and screening QC"))
        bars(out,45,130,270,[(t("输入行","Source rows"),len(rows)),(t("严格阈值命中","Strict threshold hits"),screen.get("hit_count")),(t("唯一入围身份","Unique eligible identities"),screen.get("unique_count")),(t("QC 错误","QC errors"),screen.get("error_count"))],54,"")
        panel(out,466,68,570,315,t("B   初筛得分分布","B   Screening scores"));x,y,w,h=535,116,405,200
        out.append(rect(x,y+h,w,1,"#557079"));out.append(rect(x,y,1,h,"#557079"))
        points=[(num(r.get("drugclip")),num(r.get("vina")),r) for r in rows if num(r.get("drugclip")) is not None and num(r.get("vina")) is not None]
        if points:
            xs,ys=zip(*[(a,b) for a,b,_ in points]);x0,x1=min(xs),max(xs);y0,y1=min(ys),max(ys)
            out.extend([text(x,y+h+17,label(x0),12),text(x+w-20,y+h+17,label(x1),12),text(x-42,y+10,label(y1),12),text(x-42,y+h,label(y0),12)])
            for a,b,r in points:
                selected=r.get("identity_hash") in {m["identity_hash"] for m in parents}
                color="#b45c32" if selected else "#166d73" if r.get("identity_hash") else "#919d9e"
                out.append(f'<circle cx="{x+w*(a-x0)/(x1-x0 or 1):.1f}" cy="{y+h-h*(b-y0)/(y1-y0 or 1):.1f}" r="{7 if selected else 4}" fill="{color}"/>')
        out.extend([text(x+w/3,y+h+44,"DrugCLIP score",15),text(484,109,"Vina",13)])
        panel(out,24,399,1012,293,t("C   文献先导物与代表性初筛分子","C   Literature controls and representative screened molecules"))
        picks=[m for m in mols if m["role"]=="REFERENCE"][:2]+(parents or [m for m in mols if m["role"]=="CANDIDATE"])[:2]
        for i,m in enumerate(picks):molcard(out,m,45+i*244,440,224,225)
    elif n==2:
        panel(out,24,68,605,501,t("A   结合构象与配体邻域","A   Bound pose and ligand neighborhood"))
        if s["capture"]:
            capture_label = t("母体单构象", "Single parent pose") if s.get("capture_kind") == "NATIVE_POSE" else t("已保存的叠合视图", "Saved alignment")
            caption += " · " + capture_label
            out.append(text(40,558,capture_label,14))
            image=base64.b64encode(get_blob(s["capture"])).decode();out.append(f'<image x="36" y="111" width="579" height="435" xlink:href="data:image/png;base64,{image}"/>')
        elif s["projection"]:
            p=s["projection"];both=p["ligand"]+p["receptor_ca"];xs=[v[0] for v in both];ys=[v[1] for v in both]
            scale=min(520/(max(xs)-min(xs) or 1),325/(max(ys)-min(ys) or 1))
            for color,group,r in [("#70a5a7",p["receptor_ca"],4),("#b45c32",p["ligand"],5)]:
                for a,b,_ in group:out.append(f'<circle cx="{52+(a-min(xs))*scale:.1f}" cy="{460-(b-min(ys))*scale:.1f}" r="{r}" fill="{color}"/>')
            out.append(text(43,533,t("Cα（青色）与配体（橙色），原坐标 XY 投影","Cα (teal) and ligand (orange), deposited XY projection"),15))
        else:out.append(text(46,240,t("本快照尚无合格的空间坐标。","Qualified coordinates unavailable in this snapshot."),18))
        panel(out,644,68,392,501,t("B   4.0 Å 残基指纹","B   Residue contacts at 4.0 Å"))
        states=[p for p in s["contacts"] if p["pose_id"] in s.get("first_round_poses",[])][:4];positions=sorted({int(p) for m in states for p,v in m["states"].items() if v=="OBSERVED_CONTACT"})
        for i,m in enumerate(states):
            out.append(text(660,112+i*46,m["label"][:37],12))
            for j,pos in enumerate(positions[:35]):
                v=m["states"].get(str(pos));col={"OBSERVED_CONTACT":"#176971","CONFIRMED_NON_CONTACT":"#c9dedb","OBSERVED_NON_CONTACT":"#c9dedb"}.get(v,"#d7d7d7")
                out.append(rect(660+j*10,118+i*46,8,13,col))
        for j,pos in enumerate(positions[:35]):
            if j%5==0:out.append(text(660+j*10,307,str(pos),9))
        out.append(text(660,324,t("参考结构 Jaccard","Reference Jaccard"),16))
        bars(out,660,350,250,[(m["name"],m["contacts"].get("HEAVY_ATOM_DISTANCE",{}).get("reference_jaccard")) for m in parents[:5]],34,"")
        panel(out,24,586,1012,106,t("C   共同可观测范围","C   Jointly observable coverage"))
        out.append(text(43,650,t("青色为接触，灰色为未知；缺失位置不作为阴性证据。","Teal denotes contact. Gray denotes unknown coverage. Missing positions are excluded from comparisons."),16))
    elif n==3:
        ret=s.get("figure_fishing") or {};rows=sorted(ret.get("records",[]),key=lambda r:-r["score"])[:20]
        panel(out,24,68,660,600,t("A   Top-20 预测口袋得分","A   Top 20 pocket scores"))
        bars(out,43,124,500,[(r["model_pocket_identifier"],r["score"]) for r in rows],26,"")
        panel(out,701,68,335,600,t("B   UniProt 靶点线索","B   UniProt target hints"))
        counts=Counter(r.get("accession_status") or "UNKNOWN" for r in ret.get("records",[]))
        bars(out,715,130,230,list(counts.items())[:6],48,"")
        q=next((q for q in s["queries"] if q["id"]==ret.get("handoff_id")),{})
        out.extend([text(715,432,t("3D 查询交接","3D query handoff"),16),text(715,473,str(q.get("mol_id") or "—")[:32],14),text(715,504,str(q.get("full_inchikey") or "—"),13),text(715,536,"SDF SHA-256 "+str(q.get("sdf_sha256") or "—")[:16],13)])
        if ret.get("source_kind")=="WORKFLOW_FIXTURE":
            caption+=" · WORKFLOW_FIXTURE · "+MARK
            out.extend([rect(24,644,1012,49,"#f0d8aa"),text(40,676,MARK,22,"#41341c",650)])
    else:
        panel(out,24,68,1012,270,t("A   母体与衍生物的化学结构","A   Parent and derivative structures"))
        by_id = {m.get("id"): m for m in parents}
        pairs = [(by_id[child.get("parent_id")], child) for child in children if child.get("parent_id") in by_id][:2]
        selected = []
        for i, (parent, child) in enumerate(pairs):
            x = 43 + i*502
            molcard(out, {**parent, "edit_svg":child.get("parent_edit_svg")}, x, 108, 215, 190)
            molcard(out, child, x+236, 108, 215, 190)
            status = t("核验改构位点", "Verified edit sites") if child.get("edit_svg") and child.get("parent_edit_svg") else t("改构位点图缺失", "Site highlights unavailable")
            out.append(text(x,320,status,13))
            if parent not in selected:
                selected.append(parent)
            selected.append(child)
        if not pairs:
            selected = (parents[:1] + children[:3])
            for i, m in enumerate(selected):
                molcard(out,m,45+i*244,106,220,202)
        panel(out,24,350,500,340,t("B   二轮预测与母体接触保留率","B   Prediction and parent contact retention"))
        for i,m in enumerate(selected):
            y=410+i*54;co=m["contacts"].get("HEAVY_ATOM_DISTANCE",{});ret=num(co.get("parent_retention"));ic=(m.get("prediction") or {}).get("predicted_ic50_like_nm")
            out.extend([text(43,y,m["name"]+" · "+label(ic)+" nM",14),rect(44,y+8,280*(ret or 0),10,"#176971"),text(331,y+18,(label(ret*100)+"%" if ret is not None else "—")+"  J="+label(co.get("reference_jaccard")),12)])
        panel(out,540,350,496,340,t("C   ADMET-AI 预测端点","C   ADMET-AI predicted endpoints"))
        keys=["HIA_Hou","hERG","DILI","CYP3A4_Veith"]
        for j,k in enumerate(keys):out.append(text(662+j*89,410,k,10))
        for i,m in enumerate(selected):
            y=442+i*49;out.append(text(550,y,m["name"][:17],12))
            for j,k in enumerate(keys):
                v=m["admet"].get(k,{}).get("value");x=662+j*89
                out.append(rect(x,y-15,75,26,"#e2e6e5" if v is None else f"rgb({int(210-100*max(0,min(1,v)))},220,215)"));out.append(text(x+8,y+3,label(v),13))
    out.extend([text(26,723,s["target"]+" · Snapshot SHA-256 "+sid,12),"</svg>"])
    return caption,"".join(out).encode()
