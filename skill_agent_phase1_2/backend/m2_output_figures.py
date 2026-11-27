"""Versioned M2 figures built from one immutable result snapshot."""
import csv
import io
import json
import math
from html import escape

from .comparison_graphics import label, rect, esc
from .cpu_reports import csv_cell

VERSION = "assign.m2.figures.v1"
COLORS = {"PARENT":"#1b716a","DERIVATIVE":"#ab562b","PREDICTED_REFERENCE":"#485da4","REFERENCE":"#485da4"}
STATES = {"OBSERVED_CONTACT":"#126c64","CONFIRMED_NON_CONTACT":"#ecf2f1","UNKNOWN":"#a1a5ad"}


def csv_data(spec):
    buf=io.StringIO(newline="")
    out=csv.writer(buf)
    out.writerow([csv_cell(value) for value in spec["columns"]])
    for row in spec["rows"]:
        out.writerow([csv_cell(value) for value in row])
    return buf.getvalue().encode("utf-8-sig")


def fig(title, caption, columns, rows, mode="bars"):
    return {"version":VERSION,"title":title,"caption":caption,"columns":columns,"rows":rows,"mode":mode}


def build(snapshot, pairs, groups):
    runs=snapshot["runs"]
    labels={p["pose_id"]:r["ligand_name"] for r in runs for p in r["poses"] if p.get("pose_id")}
    labels.update({p["pose_id"]:p["label"] for p in snapshot.get("experimental_references",[])})
    molecules={r["full_inchikey"]:r["ligand_name"] for r in runs}
    roles={r["ligand_name"]:r["role"] for r in runs}
    figures={}
    positive=[r for r in runs if r["affinity"].get("ic50_like_nm") is not None]
    if positive:
        rows=[[r["ligand_name"],str(r["seed"]) if r.get("seed") is not None else "Unknown",r["affinity"]["ic50_like_nm"]]
              for r in sorted(positive,key=lambda r:(r["ligand_name"],r["seed"] if r.get("seed") is not None else -1))]
        figures["affinity-seeds"]=fig("Predicted affinity by run","Model-derived IC50-like concentration (nM). Independent seeds are model repeats.",["Molecule","Seed","IC50-like (nM)"],rows,"logpoints")
    matched=[[r["ligand_name"],str(r["seed"]),r["confidence"]["selected_iptm"]] for r in positive
             if r.get("confidence_scope")=="AFFINITY_INTERNAL_SAMPLE" and isinstance(r["confidence"].get("selected_iptm"),(int,float))]
    if matched:
        figures["selected-iptm"]=fig("Selected affinity-sample confidence","iPTM belongs to the selected internal affinity sample for the displayed seed. This is a predicted structural score.",["Molecule","Seed","iPTM"],matched,"fraction")
    estimates={(s["full_inchikey"],s["sequence_sha256"],s["comparison_protocol"]):s for s in snapshot["summaries"] if s["median_ic50_like_nm"] is not None}
    changes=[]
    for e in snapshot["lineage"]:
        for (key,seq,protocol),d in estimates.items():
            p=estimates.get((e["parent_inchikey"],seq,protocol))
            if e["child_inchikey"]!=key or not p or p["seeds"]!=d["seeds"]:continue
            ratio=d["median_ic50_like_nm"]/p["median_ic50_like_nm"]
            if math.isfinite(ratio):
                changes.append([molecules[key],molecules[e["parent_inchikey"]],ratio])
    if changes:
        figures["derivative-affinity"]=fig("Derivative / parent predicted concentration","Ratio of matched-seed median IC50-like concentrations. Above one indicates a higher predicted concentration.",["Derivative","Parent","Fold change"],changes)
    # Figures show one predeclared threshold. The archive retains every registered layer.
    selected=[(meta,d) for meta,d in pairs if d["method"]=="HEAVY_ATOM_DISTANCE" and d["threshold"]==4]
    if selected:
        cells=[[labels[m["left_pose"]],labels[m["right_pose"]],d["jaccard"]] for m,d in selected]
        figures["pairwise-jaccard"]=fig("Distance-contact Jaccard","4.0 Å. Each pair uses its own jointly decidable receptor positions.",["Left","Right","Jaccard"],cells,"heat")
        change=[];retention=[]
        for _,d in selected:
            p=d.get("parent_change")
            if p:
                derivative=labels[p["derivative"]]
                retention.append([derivative,labels[p["parent"]],p["ratio"]])
                for key in ("shared","lost","gained"):
                    change.append([derivative,key,len(p[key])])
        if retention:
            figures["parent-retention"]=fig("Parent contact retention","4.0 Å. Shared / parent contacts among jointly decidable positions. An empty denominator is unavailable.",["Derivative","Parent","Parent contact retention"],retention,"fraction")
            figures["contact-changes"]=fig("Contacts shared, lost and gained","4.0 Å. Counts use each parent–derivative pair's jointly decidable positions.",["Derivative","Change","Residues"],change)
    for _,g in groups:
        if g["method"]!="HEAVY_ATOM_DISTANCE":continue
        ids=g["members"];analysis=dict(zip(g["analyses"],ids))
        layer=next((layer for layer in g["layers"] if layer["threshold"]==4),None)
        if not layer:continue
        figures["group-jaccard"]=fig("Group-common distance-contact Jaccard","4.0 Å. All pairs use the same "+str(len(layer["common"]))+" jointly decidable receptor positions across "+str(len(ids))+" structures.",["Left","Right","Jaccard"],
                      [[labels[analysis[p["left_id"]]],labels[analysis[p["right_id"]]],p["jaccard"]] for p in layer["pairs"]],"heat")
        figures["contact-fingerprint"]=fig("Receptor contact fingerprint","4.0 Å. Canonical target positions are ordered from left to right. The CSV retains their exact indices.",
                ["Canonical position",*[labels[i] for i in ids]],[[int(k),*v] for k,v in sorted(layer["fingerprint"].items(),key=lambda item:int(item[0]))],"fingerprint")
    for f in figures.values():f["role_colors"]={k:COLORS.get(v,"#526d82") for k,v in roles.items()}
    return figures


def render(spec, snapshot_hash):
    title=spec["title"];rows=spec["rows"];cols=spec["columns"];mode=spec["mode"]
    marks=[label(36,42,title,25,weight=650)]
    height=155
    if mode=="fingerprint":
        width=755/max(len(rows),1)
        for i,name in enumerate(cols[1:]):
            y=82+35*i;marks.append(label(208,y+15,name[:26],15,anchor="end"))
            for j,row in enumerate(rows):
                marks.append(rect(222+j*width,y,width+.02,19,STATES[row[i+1]]))
        if rows:
            for j in sorted(set([0,len(rows)//2,len(rows)-1])):
                marks.append(label(222+j*width,99+35*(len(cols)-1),rows[j][0],13,anchor="middle"))
        y=132+35*(len(cols)-1)
        for i,(state,color) in enumerate(STATES.items()):
            x=34+i*310;marks.extend([rect(x,y-13,17,17,color),label(x+23,y,state.replace("_"," ").capitalize(),14)])
        height=y+35
    elif mode=="heat":
        names=list(dict.fromkeys([r[0] for r in rows]+[r[1] for r in rows]))
        w=700/max(1,len(names));lookup={tuple(sorted((a,b))):v for a,b,v in rows}
        for i,a in enumerate(names):
            marks.append(label(218+(i+.5)*w,86,a[:22],14,anchor="middle"))
            y=100+61*i;marks.append(label(202,y+31,a[:22],16,anchor="end"))
            for j,b in enumerate(names):
                key=tuple(sorted((a,b)));v=lookup.get(key);x=218+j*w
                fill=("#e4e6eb" if v is None else "#%02x%02x%02x"%(int(231-208*v),int(244-139*v),int(242-147*v)))
                marks.extend([rect(x,y,w-3,57,fill),label(x+w/2,y+34,("—" if a==b else "N/A") if v is None else f"{v:.3f}",16,
                         "#fff" if v is not None and v>.66 else "#193846",anchor="middle")])
        height=144+61*len(names)
        marks.append(label(35,height-14,"Jaccard   0–1     ·     N/A = unavailable     ·     diagonal = no registered self comparison",13))
    else:
        values=[r[-1] for r in rows if r[-1] is not None]
        log=mode=="logpoints";values=[math.log10(v) for v in values] if log else values
        lo=(math.floor(min(values)) if log and values else 0);hi=(math.ceil(max(values)) if log and values else (1 if mode=="fraction" else max(values,default=1)))
        if hi<=lo:hi=lo+1
        scale=lambda v:360+465*(v-lo)/(hi-lo)
        marks.extend([label(38,81,cols[0],15),label(230,81,cols[1],15),label(360,81,cols[-1]+(" · log scale" if log else ""),15)])
        for i,row in enumerate(rows):
            y=104+31*i;value=row[-1];color=spec["role_colors"].get(row[0],"#467679")
            marks.extend([label(38,y+11,row[0][:24],14),label(230,y+11,row[1][:20],14)])
            if value is None:
                marks.append(label(365,y+11,"N/A",14));continue
            end=scale(math.log10(value) if log else value)
            marks.append(rect(360,y+3,465,1,"#ccd6d8"))
            marks.append(f'<circle cx="{end:.3f}" cy="{y+3}" r="5.5" fill="{color}"/>' if log else rect(360,y-2,max(0,end-360),10,color))
            marks.append(label(853,y+11,f"{value:.5g}",14))
        height=154+31*len(rows)
        marks.extend([label(360,height-18,(f"{10**lo:g}" if log else f"{lo:g}"),13),label(825,height-18,(f"{10**hi:g}" if log else f"{hi:g}"),13,anchor="end")])
    meta={**spec,"snapshot_sha256":snapshot_hash}
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="{height}" viewBox="0 0 1000 {height}"><title>'+escape(title)+'</title><metadata>'+
            esc(json.dumps(meta,ensure_ascii=False,allow_nan=False,separators=(",",":")))+'</metadata><rect width="100%" height="100%" fill="white"/><g font-family="Arial,sans-serif">'+"".join(marks)+"</g></svg>").encode()

