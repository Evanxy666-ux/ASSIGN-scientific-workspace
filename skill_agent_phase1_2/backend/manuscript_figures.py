"""Publication figures drawn only from the frozen study snapshot."""
import base64
import html
import json
import math
from collections import Counter
from xml.etree import ElementTree as ET
from .cpu_storage import get_blob

WIDTH,HEIGHT=1400,960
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
    out.extend([rect(x,y,w,h,"#f4f7f8"),text(x+14,y+26,title,18,"#244e54",650)])


def molcard(out,m,x,y,w,h):
    if m.get("edit_svg") or m.get("svg"):
        svg=ET.fromstring(m.get("edit_svg") or m["svg"])
        for k,v in (("x",x),("y",y),("width",w),("height",h-43)):
            svg.set(k,str(v))
        out.append(ET.tostring(svg,encoding="unicode"))
    out.extend([text(x,y+h-24,m["name"][:30],15),text(x,y+h-5,"MW "+label(m["properties"].get("MW"))+"   cLogP "+label(m["properties"].get("cLogP"))+"   QED "+label(m["properties"].get("QED")),13)])


def ticks(out,x,y,width,height,low,high):
    for j in range(6):
        u=x+j*width/5
        out.extend([rect(u,y,1,height,"#cbd9dc"),text(u-10,y+height+21,label(low+(high-low)*j/5),14)])


def bar_scale(out,x,y,w,h,series):
    valid=[num(v) for v in series if num(v) is not None]
    low,high=min([0]+valid),max([0]+valid)
    if low==high:high=low+1
    ticks(out,x,y,w,h,low,high)
    return lambda v:x+(v-low)*w/(high-low)


def bar(out,scale,val,y,color,thick=13):
    if num(val) is None:return
    a,b=scale(0),scale(float(val))
    out.append(rect(min(a,b),y,abs(a-b),thick,color))


def heat(v):
    if v is None:return "#e3e6e7"
    v=max(0,min(1,v))
    return f"rgb({int(233-215*v)},{int(245-134*v)},{int(242-120*v)})"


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
        panel(out,24,70,520,455,t("(a)   化学身份与筛选漏斗","(a)   Chemical identity and screening"))
        total=screen.get("row_count",len(rows))
        stages=[(t("输入行","Input"),total),(t("阈值命中","Hits"),screen.get("hit_count")),
                (t("合格身份","Eligible"),screen.get("unique_count")),(t("异常行","QC errors"),screen.get("error_count"))]
        for i,(name,v) in enumerate(stages):
            y=151+i*89
            out.extend([text(53,y,name,18),text(374,y,f"{label(v)}  /  {v/total:.1%}" if total and v is not None else "—",17),
                        rect(53,y+12,445,21,"#e0ebeb")])
            if total and v is not None:out.append(rect(53,y+12,445*v/total,21,COLORS[[0,2,4,1][i]]))
        panel(out,562,70,812,455,t("(b)   对接与口袋匹配评分","(b)   Docking and pocket scores"))
        x,y,w,h=661,158,607,272
        points=[(num(r.get("drugclip")),num(r.get("vina")),r) for r in rows if num(r.get("drugclip")) is not None and num(r.get("vina")) is not None]
        if points:
            cut=num(screen.get("threshold"))
            xs,ys=map(list,zip(*[(a,b) for a,b,_ in points]))
            if cut is not None:ys.append(cut)
            dx,dy=(max(xs)-min(xs) or 1)*.1,(max(ys)-min(ys) or 1)*.1
            x0,x1=min(xs)-dx,max(xs)+dx
            y0,y1=min(ys)-dy,max(ys)+dy
            ticks(out,x,y,w,h,x0,x1)
            to_y=lambda v:y+h-h*(v-y0)/(y1-y0)
            for j in range(6):
                value=y0+(y1-y0)*j/5
                out.extend([rect(x,to_y(value),w,1,"#d2dfe1"),text(x-60,to_y(value)+5,label(value),14)])
            if cut is not None:
                out.extend([f'<path d="M{x} {to_y(cut)}h{w}" stroke="#894829" stroke-width="2" stroke-dasharray="7 5"/>',
                            text(x+w+3,to_y(cut)+4,"< "+label(cut),14,COLORS[1])])
            for a,bv,r in points:
                selected=r.get("identity_hash") in {m.get("identity_hash") for m in parents if m.get("identity_hash")}
                color=COLORS[1] if selected else COLORS[0] if r.get("identity_hash") else "#919d9e"
                u,v=x+w*(a-x0)/(x1-x0),to_y(bv)
                out.append(f'<circle cx="{u:.1f}" cy="{v:.1f}" r="{8 if selected else 5}" fill="{color}"/>')
                if selected or bv==min(ys[:-1] if cut is not None else ys):
                    out.append(text(min(u+10,1190),v-10,str(r.get("mol_id",""))[:15],14,color,650))
        else:out.append(text(730,304,t("缺少成对得分","Paired scores unavailable"),19))
        out.extend([text(592,130,"Vina (kcal/mol)",16),text(898,488,"DrugCLIP score",17),rect(1026,115,15,15,COLORS[0]),
                    text(1048,129,t("初筛分子","Screened")),rect(1160,115,15,15,COLORS[1]),text(1182,129,t("母体","Parent"))])
        panel(out,24,546,1350,368,t("(c)   参考先导物与代表性入围分子","(c)   Literature leads and representative molecules"))
        shortlist=sorted((m for m in mols if m["role"]=="CANDIDATE"),
                         key=lambda m:float(m["vina"]) if num(m.get("vina")) is not None else math.inf)
        picks=([m for m in mols if m["role"]=="REFERENCE"][:2]+parents+shortlist)[:4]
        for i,m in enumerate(picks):molcard(out,m,46+(4-len(picks))*166+i*332,608,310,267)
        if not picks:out.append(text(52,640,t("暂无登记结构","No structures registered")))
    elif n==2:
        panel(out,24,68,605,501,t("(a)   结合构象与配体邻域","(a)   Bound pose and ligand neighborhood"))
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
            length=5 if scale*5<480 else 1
            out.extend([rect(54,490,scale*length,3,"#173036"),text(57,482,str(length)+" Å",14)])
            out.append(text(43,533,t("Cα（青色）与配体（橙色），原坐标 XY 投影","Cα (teal) and ligand (orange), deposited XY projection"),15))
        else:out.append(text(46,240,t("本快照尚无合格的空间坐标。","Qualified coordinates unavailable in this snapshot."),18))
        panel(out,647,68,727,501,t("(b)   4.0 Å 残基接触矩阵","(b)   Residue contacts at 4.0 Å"))
        states=[p for p in s["contacts"] if p["pose_id"] in s.get("first_round_poses",[])][:4]
        positions=sorted({int(p) for m in states for p,v in m["states"].items() if v=="OBSERVED_CONTACT"})
        for block in range(2):
            at=146+block*175
            for j,pos in enumerate(positions[block*18:(block+1)*18]):
                x=820+j*29
                out.append(text(x,at,str(pos),12))
                for i,m in enumerate(states):
                    v=m["states"].get(str(pos))
                    color={"OBSERVED_CONTACT":"#176971","CONFIRMED_NON_CONTACT":"#c9dedb","OBSERVED_NON_CONTACT":"#c9dedb"}.get(v,"#d4d5d5")
                    if j==0:out.append(text(662,at+24+i*31,str(m.get("label") or "—")[:19],13))
                    out.append(rect(x,at+6+i*31,26,26,color))
        if not positions:out.append(text(680,230,t("暂无可比较的接触","No comparable contacts")))
        if len(positions)>36:out.append(text(680,477,t("仅显示前 36 个位置","First 36 positions shown")))
        for i,(color,name) in enumerate([("#176971",t("接触","Contact")),("#c9dedb",t("未接触","Non-contact")),("#d4d5d5",t("未知","Unknown"))]):
            out.extend([rect(670+i*212,508,20,20,color),text(697+i*212,524,name)])
        panel(out,24,589,1350,325,t("(c)   与实验参考的接触重合度及 PLIP 化学分型","(c)   Reference overlap and PLIP interaction counts"))
        out.append(text(45,655,"4.0 Å Jaccard · "+", ".join(dict.fromkeys(str(r.get("pdb_entry") or "") for r in s.get("experimental_references",[])))[:30],16))
        ticks(out,206,682,301,159,0,1)
        for i,m in enumerate((parents+children)[:4]):
            val=m["contacts"].get("HEAVY_ATOM_DISTANCE",{}).get("reference_jaccard")
            y=709+i*37
            out.extend([text(45,y,m["name"][:17]),text(524,y,label(val))])
            bar(out,lambda v:206+v*301,val,y-13,COLORS[0])
        plip=list(s.get("plip",{}).values())[:5]
        types=[("hydrogen_bond",t("氢键","H-bond")),("hydrophobic_interaction",t("疏水","Hydrophobic")),
               ("salt_bridge",t("盐桥","Salt bridge")),("pi_stack",t("π 堆积","π stack")),("",t("其他","Other"))]
        for i,(_,name) in enumerate(types):
            out.extend([rect(635+143*i,644,13,13,COLORS[i]),text(656+i*143,655,name,14)])
        if plip:
            scale=bar_scale(out,825,682,444,170,[r["total"] for r in plip])
            for j,r in enumerate(plip):
                y=705+j*32
                out.append(text(635,y,str(r["label"] or "—")[:21],14))
                count=0
                for i,(kind,_) in enumerate(types):
                    val=r["counts"].get(kind,0) if kind else r["total"]-count
                    out.append(rect(scale(count),y-14,scale(count+val)-scale(count),18,COLORS[i]))
                    count+=val
                out.append(text(1285,y,count,15))
        else:out.append(text(665,748,t("无已登记 PLIP 结果","PLIP unavailable")))
    elif n==3:
        ret=s.get("figure_fishing") or {}
        rows=sorted([r for r in ret.get("records",[]) if num(r.get("score")) is not None],key=lambda r:-float(r["score"]))[:20]
        panel(out,24,68,843,784,t("(a)   Top-20 预测口袋与靶点线索","(a)   Top 20 predicted pockets and target hints"))
        scale=bar_scale(out,354,132,410,635,[r["score"] for r in rows])
        for i,r in enumerate(rows):
            at=158+i*31
            out.extend([text(41,at,str(r["model_pocket_identifier"])[:25],14),
                        text(263,at,str(r.get("target_accession_hint") or "—")[:11],13,COLORS[0]),text(780,at,label(r["score"]),14)])
            bar(out,scale,r["score"],at-12,COLORS[0])
        out.append(text(500,823,"DrugCLIP score",17))
        if not rows:out.append(text(64,240,t("缺少返回结果","No results available")))
        panel(out,887,68,487,784,t("(b)   UniProt 线索与查询分子","(b)   UniProt hints and query"))
        counts=Counter(r.get("target_accession_hint") or t("无编号","Unassigned") for r in ret.get("records",[]))
        series=counts.most_common(6)
        scale=bar_scale(out,1040,132,250,230,[v for _,v in series])
        for i,(name,val) in enumerate(series):
            at=159+i*36
            out.extend([text(906,at,name[:15],15),text(1304,at,val)])
            bar(out,scale,val,at-12,COLORS[2])
        q=next((q for q in s["queries"] if q["id"]==ret.get("handoff_id")),{})
        out.append(text(906,448,t("三维查询 · SDF","3D query · SDF")+"   "+str(q.get("mol_id") or "—")[:25],17))
        if q.get("sdf_sha256"):
            lines=get_blob(q["sdf_sha256"]).decode("utf-8",errors="replace").splitlines()
            if len(lines)>4 and "V2000" in lines[3]:
                atoms,bonds=int(lines[3][:3]),int(lines[3][3:6])
                xyz=[(float(r[:10]),float(r[10:20]),float(r[20:30]),r[31:34].strip()) for r in lines[4:4+atoms]]
                if xyz:
                    xx,yy,zz,_=zip(*xyz)
                    f=min(369/(max(xx)-min(xx) or 1),285/(max(yy)-min(yy) or 1))
                    points=[(947+(x-min(xx))*f,790-(y-min(yy))*f) for x,y,_,_ in xyz]
                    for bond in lines[4+atoms:4+atoms+bonds]:
                        x,y=points[int(bond[:3])-1];u,v=points[int(bond[3:6])-1]
                        out.append(f'<path d="M{x} {y}L{u} {v}" stroke="#90a9af" stroke-width="4"/>')
                    for i,(_,_,z,atom) in sorted(enumerate(xyz),key=lambda row:row[1][2]):
                        x,y=points[i];radius=4+5*(z-min(zz))/(max(zz)-min(zz) or 1)
                        col={"H":"#c9d7d7","N":"#3675bd","O":"#bc543c","C":"#234451"}.get(atom,"#b3882e")
                        out.append(f'<circle cx="{x}" cy="{y}" r="{radius}" fill="{col}"/>')
        if ret.get("source_kind")=="WORKFLOW_FIXTURE":
            caption+=" · WORKFLOW_FIXTURE · "+MARK
            out.extend([rect(24,868,1350,52,"#f0d8aa"),text(40,901,MARK,22,"#41341c",650)])
    else:
        panel(out,24,68,1350,326,t("(a)   母体与衍生物的化学结构","(a)   Parent and derivative structures"))
        by_id = {m.get("id"): m for m in parents}
        pairs = [(by_id[child.get("parent_id")], child) for child in children if child.get("parent_id") in by_id][:2]
        selected = []
        for i, (parent, child) in enumerate(pairs):
            x = 48 + i*667 + (2-len(pairs))*333
            out.append(text(x+296,215,"→",29))
            molcard(out, {**parent, "edit_svg":child.get("parent_edit_svg")}, x, 108, 284, 239)
            molcard(out, child, x+341, 108, 284, 239)
            status = t("核验改构位点", "Verified edit sites") if child.get("edit_svg") and child.get("parent_edit_svg") else t("改构位点图缺失", "Site highlights unavailable")
            out.append(text(x,376,status,13))
            if parent not in selected:
                selected.append(parent)
            selected.append(child)
        if not pairs:
            selected = (parents[:1] + children[:3])
            for i, m in enumerate(selected):
                molcard(out,m,45+i*244,106,220,202)
        panel(out,24,414,620,505,t("(b)   预测读出与接触保留率","(b)   Predictions and contact retention"))
        panel(out,662,414,712,505,t("(c)   理化性质与 ADMET 预测","(c)   Properties and ADMET predictions"))
        for i,m in enumerate(selected):
            out.extend([rect(44+146*i,471,13,13,COLORS[i]),text(64+i*146,483,m["name"][:14],13)])
        for j,name in enumerate(["Predicted IC50-like (nM)","P(binder)","4.0 Å Jaccard",t("母体接触保留率 (%)","Parent retention (%)")]):
            y=522+97*j
            values=[]
            for m in selected:
                co=m["contacts"].get("HEAVY_ATOM_DISTANCE",{});pred=m.get("prediction") or {}
                retention=co.get("parent_retention")
                values.append([pred.get("predicted_ic50_like_nm"),pred.get("binder_probability"),co.get("reference_jaccard"),
                               None if retention is None else retention*100][j])
            out.append(text(44,y+15,name,14))
            scale=bar_scale(out,243,y,283,58,values if not j else [100 if j==3 else 1])
            for i,v in enumerate(values):
                bar(out,scale,v,y+i*15,COLORS[i],11)
                out.append(text(545,y+i*15+11,label(v),13))
        keys=["QED","Solubility_AqSolDB","HIA_Hou","CYP3A4_Veith","hERG","DILI"]
        for j,k in enumerate(keys):
            x=825+j*87
            title=["QED","Solubility","HIA","CYP3A4","hERG","DILI"][j]
            out.append(text(x,500,title,14))
            units={r["admet"].get(k,{}).get("units") for r in selected}-{None,""}
            out.append(text(x,523,str(next(iter(units)))[:12] if len(units)==1 else "—",12))
            for i,m in enumerate(selected):
                y=546+i*57
                if j==0:out.append(text(679,y+26,m["name"][:16],14))
                val=num(m["properties"].get("QED") if j==0 else m["admet"].get(k,{}).get("value"))
                strength=None if val is None else (val+10)/12 if j==1 else val
                out.extend([rect(x,y,84,53,heat(strength)),text(x+12,y+30,label(val),15,
                            "white" if strength is not None and strength>.65 else "#14323c")])
        for i in range(101):out.append(rect(692+i*4,806,4.1,18,heat(i/100)))
        out.extend([text(692,849,"0",15),text(1080,849,"1",15),rect(1150,806,19,18,heat(None)),
                    text(1178,821,t("缺测","Missing"),14),text(692,889,t("色标范围 0–1，溶解度单独映射 −10 至 2。","Scale 0–1. Solubility mapped separately from −10 to 2."),15)])
    out.extend([text(26,945,s["target"]+"    /    ASSIGN   ·   "+t("预测与研究证据","Computational research evidence"),14),"</svg>"])
    return caption,"".join(out).encode()
