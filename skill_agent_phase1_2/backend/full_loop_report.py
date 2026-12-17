"""Distribution panels and audit tables built from the frozen study, without fresh lookups."""
from collections import Counter
import html
import json
import math
from .manuscript_figures import text,rect,label,heat


def enhance(doc, sections, en):
    def t(z,e):
        return e if en else z
    def append(i, paragraph, figures, *tables):
        part = sections[i-1]
        part["paragraphs"].append(paragraph)
        part["text"]="\n\n".join(part["paragraphs"])
        part["additional_figures"]=figures
        part["tables"]=list(tables)
    groups = doc["groups"]
    primary = [g for g in groups if g["role"]=="PRIMARY_TARGET"]
    panel = doc["proteins"] or {}
    campaign = doc["campaign"] or {}
    def table(title,columns,rows):
        return dict(title=title,columns=columns,rows=[[str(v) if v is not None else "—" for v in row] for row in rows])
    def audit(g):
        originals=sum(k.endswith(".py") for k in g["assets"] or {})
        return [g["name"],g["accession"],g["protocol"],f"{originals}/9",
                f"{sum(bool(x.get('remap')) for x in g['seeds'])}/{g['total']}",
                f"{g['stereo_pass']}/{g['total']}",f"{g['contact_n']}/{g['total']}"]
    append(3,t("亲和力以逐分子预测 IC50-like 中位数和四分位数表示。接触按同一构建体、协议和冻结比对分组，4.0 Å 内达到至少半数种子支持的残基列入共识。不可评估位点保持未知。种子描述模型离散性，不是生物学重复。",
               "Within each construct, protocol and frozen alignment, we report median predicted IC50-like values and quartiles. A consensus contact was within 4.0 Å in at least half the seeds. Unresolved sites remain unknown. Seeds measure model dispersion, not biological replication."),
           [5],
           table(t("表 2 · 主靶点预测 IC50-like (nM)","Table 2 · Primary predicted IC50-like (nM)"),
                 [t("分子","Ligand"),"N",t("中位数","Median"),"Q25–Q75","Min–Max","P(binder)",t("保留率","Retention")],
                 [[g["name"],g["n"],label(g["median_nm"]),label(g["q25"])+"–"+label(g["q75"]),
                   label(g["min_nm"])+"–"+label(g["max_nm"]),label(g["binder_median"]),
                   label(g["retention_pct"])+"%"] for g in primary]),
           table(t("表 3 · Full D2 原件、原子重映射与构象审计","Table 3 · Full D2 asset, remapping and pose audit"),
                 [t("分子","Ligand"),"UniProt",t("协议","Protocol"),t("原件","Assets"),t("重映射","Remap"),
                  t("立体保真","Stereo"),"4.0 Å"],[audit(g) for g in groups if g["protocol"]=="D2"]),
           table(t("表 4 · 与参考结构的共识接触比较","Table 4 · Reference contact overlap"),
                 [t("分子","Ligand"),t("参考","Reference"),t("可评估位点","Evaluable sites"),"Jaccard"],
                 [[g["name"],r["name"],r["evaluable"],label(r["jaccard"])] for g in primary for r in g["references"]]))
    windows = panel.get("windows",[])
    append(4,t(f"用户提供的 {panel.get('pockets','—')} 个口袋合并为 {panel.get('count','—')} 个蛋白，查询归属未经服务商认证。反钓仅提供探索性靶点假设。未进入 Top-100 不等于无结合，安全相关靶点命中不等于确证毒性。不同窗口不能直接推断选择性。",
               f"The user-supplied set comprises {panel.get('pockets','—')} pockets and {panel.get('count','—')} proteins. Query attribution has no provider attestation. These are exploratory target hypotheses. Top-100 absence does not exclude binding. A safety-related hit does not establish toxicity. Different windows cannot establish selectivity."),[6],
           table(t("表 5 · 脱靶窗口预测 IC50-like (nM)","Table 5 · Off-target predicted IC50-like (nM)"),
                 ["UniProt",t("基因","Gene"),t("残基区间","Span"),"N",t("中位数","Median"),"Q25–Q75"],
                 [[w["accession"],w["gene_symbol"],f"{w['start']}–{w['end']}",g["n"],label(g["median_nm"]),
                   label(g["q25"])+"–"+label(g["q75"])] for w in windows for g in w["groups"]]))
    recovery = t(f"其中 {campaign.get('supplemental')} 个为本地规则补位，原策略臂和拒绝记录保留。",
                 f"Local rules filled {campaign.get('supplemental')} rejected slots. Original arm and rejection records were retained.") if campaign.get("supplemental") else ""
    append(5,t(f"在 {campaign.get('done','—')} 个改构槽位中，{campaign.get('geometry','—')} 个唯一新结构通过三维及立体化学检查，{campaign.get('admet','—')} 个完成本地 ADMET。初筛采用启发式排序。提名对象是待实验验证的计算与机制探针。",
               f"Of {campaign.get('done','—')} proposals, {campaign.get('geometry','—')} unique new structures passed geometry and stereo checks. Local ADMET covered {campaign.get('admet','—')} products. Shortlisting was heuristic. Nominations are computational and mechanistic probes pending experimental validation.")+" "+recovery,[7])


def figure(doc,n,locale,sid):
    def t(z,e):
        return e if locale=="en" else z
    teal,amber,ink,muted="#127974","#cb7531","#153d47","#51717a"
    title = {5:t("主靶点 · 跨种子预测与口袋共识","Primary target · Seed distributions and contact consensus"),
             6:t("反钓 · 蛋白去重与脱靶窗口","Target fishing · Protein ranking and off-target windows"),
             7:t("SynCraft · 从改构到提名","SynCraft · From designs to nominations")}[n]
    caption = t("图 ","Figure ")+str(n)+" · "+title
    out=['<svg xmlns="http://www.w3.org/2000/svg" width="1400" height="960" viewBox="0 0 1400 960" font-family="Arial, Microsoft YaHei, sans-serif">',
         '<metadata>'+html.escape(json.dumps({"snapshot_sha256":sid,"figure":n,"locale":locale}))+'</metadata>',
         '<title>'+html.escape(caption)+'</title>',
         rect(0,0,1400,960,"white"),rect(55,44,8,40,teal),text(82,78,caption,33,ink,700)]
    primary = [g for g in doc["groups"] if g["role"]=="PRIMARY_TARGET" and g["protocol"]=="D2"]
    def line(x,y,a,b,color="#dce7e8",width=1):
        return f'<line x1="{x}" y1="{y}" x2="{a}" y2="{b}" stroke="{color}" stroke-width="{width}"/>'
    if n==5:
        rows=primary[:12]
        out.append(text(55,135,t("a   预测 IC50-like (nM) · 四分位距与各次预测","a   Predicted IC50-like (nM) · IQR and individual seeds"),21,ink,600))
        values=[r["nm"] for g in rows for r in g["seeds"] if r.get("nm")]
        lo=math.floor(math.log10(min(values or [1])))
        hi=max(lo+1,math.ceil(math.log10(max(values or [10]))))
        def x(v):
            return 300+980*(math.log10(v)-lo)/(hi-lo)
        for p in range(lo,hi+1):
            xx=x(10**p)
            out.extend([line(xx,160,xx,477),text(xx-10,498,f"{10**p:g}",16,muted)])
        for i,g in enumerate(rows):
            y=177+i*25
            out.append(text(55,y+5,str(g["name"])[:22],16))
            if g["median_nm"]:
                out.extend([line(x(g["min_nm"]),y,x(g["max_nm"]),y,teal,2),
                            rect(x(g["q25"]),y-8,max(2,x(g["q75"])-x(g["q25"])),16,"#b4e2db"),
                            line(x(g["median_nm"]),y-10,x(g["median_nm"]),y+10,teal,4)])
                for j,r in enumerate(g["seeds"]):
                    if r.get("nm"):
                        out.append(f'<circle cx="{x(r["nm"])}" cy="{y+((j%5)-2)*2.5}" r="3.5" fill="{amber}"/>')
        out.append(text(55,553,t("b   4.0 Å 接触 · 多数共识位点","b   4.0 Å contacts · majority sites"),21,ink,600))
        sites=sorted(p for p,_ in Counter(p for g in rows for p in g["consensus"]).most_common(24))
        for j,p in enumerate(sites):
            xx=300+43*j
            out.append(text(xx,592,p,15))
            for i,g in enumerate(rows):
                y=607+i*22
                if not j:
                    out.append(text(55,y+15,str(g["name"])[:22],15))
                out.append(rect(xx,y,40,19,teal if p in g["consensus"] else "#e3efee" if p in g["evaluable"] else "#b9bfc2"))
        out.append(text(55,902,t("深青为多数接触，浅青为未达共识，灰色为未知。","Teal marks consensus, pale cells mark below-threshold sites and grey marks missing evidence."),17))
    elif n==6:
        panel=doc.get("proteins") or {}
        proteins=panel.get("proteins",[])
        out.append(text(55,148,t("a   每个蛋白对应的口袋数 · 按首次出现排序","a   Pockets per protein · first appearance"),23,ink,600))
        max_hits=max([p["count"] for p in proteins]+[1])
        for value in range(max_hits+1):
            y=422-230*value/max_hits
            out.extend([line(110,y,1320,y),text(66,y+5,value,17)])
        for j,p in enumerate(proteins[:100]):
            dx=1200/max(1,min(100,len(proteins)))
            h=230*p["count"]/max_hits
            out.append(rect(110+j*dx,422-h,dx*.74,h,teal if p["count"]==1 else amber))
            if j%10==0:
                out.append(text(110+j*dx,449,j+1,16))
        out.append(text(55,535,t("b   功能域与原始全长 · 氨基酸残基","b   Functional windows along the full sequence · residues"),23,ink,600))
        for i,w in enumerate(panel.get("windows",[])[:4]):
            length=next((p["length"] for p in proteins if p["accession"]==w["accession"] and p.get("length")),None)
            if not length:
                continue
            y=597+i*75
            out.extend([text(55,y+18,w["gene_symbol"] or w["accession"],20),rect(255,y,830,24,"#deebea"),
                        rect(255+830*(w["start"]-1)/length,y,830*(w["end"]-w["start"]+1)/length,24,teal),
                        text(1110,y+18,f"{w['start']}–{w['end']} / {length}",19)])
        out.append(text(55,900,t("探索性假设。排名缺失不代表无结合，命中不代表毒性。","Exploratory hypotheses only. Ranks do not establish binding or toxicity."),18))
    else:
        c=doc.get("campaign") or {}
        fields=[t("尝试","Attempts"),t("合法","Valid"),t("唯一新结构","Unique novel"),"3D / Stereo","ADMET",t("上云复核","Cloud review"),t("提名探针","Nominated probes")]
        valid={g["molecule_id"] for g in primary if g["n"]==g["total"]==g["stereo_pass"]==g["contact_n"]==5
               and g["construct_id"]==c.get("construct_id") and g["frozen_msa_sha256"]==c.get("frozen_msa_sha256")
               and g["protocol"]=="D2" and g["molecule_id"] in c.get("top8",[])}
        counts=[c.get("done"),c.get("valid"),len(c["items"]) if c else None,c.get("geometry"),c.get("admet"),
                len(valid) if c else None,len(valid.intersection((doc.get("nomination") or {}).get("nominated_molecule_ids",[])))]
        for i,(name,value) in enumerate(zip(fields,counts)):
            y=178+i*91
            width=845*(value or 0)/max(c.get("total_slots",1),1)
            out.extend([text(65,y+32,name,22,ink,600),rect(322,y,845,48,"#eff4f4"),
                        rect(322,y,width,48,teal if i<5 else amber),text(1208,y+32,label(value),23,ink,600)])
        out.append(text(65,885,t("本地启发式优选。实验待验证。","Heuristic selection. Experimental validation is pending."),19))
    return caption,("".join(out)+"</svg>").encode()
