"""Reproducible figures from an authorized, frozen molecule pair or batch."""
import csv
import hashlib
import html
import io
import json
import math
import struct
import subprocess
import zlib
from pathlib import Path
from threading import BoundedSemaphore

from fastapi import HTTPException

from ..scientific.contracts import digest

LEGACY_VERSION = "ASSIGN_COMPARISON_FIGURE_V1"
VERSION = "ASSIGN_COMPARISON_FIGURE_V2"
STYLE = {"font": "Arial, sans-serif", "left": "#166e70", "right": "#994a16",
         "ink": "#193846", "neutral": "#e8eef0", "width": 1000,
         "raster_long_edge": 3000, "precision": 5, "delta": "right_minus_left",
         "heat_domain": [0, 1]}
RASTER = Path(__file__).resolve().parents[1] / "web" / "render-comparison.cjs"
RASTER_SLOT = BoundedSemaphore(1)
PAIR_VIEWS = ("structures", "scaffolds", "properties", "differences")
METHOD_NAMES = {"MORGAN_R2_2048_CHIRAL_V1": "Chiral Morgan",
                "MORGAN_R2_2048_CONNECTIVITY_V1": "Connectivity Morgan"}


def esc(value):
    return html.escape(str(value), quote=True)


def number(value):
    return f"{value:.5f}".rstrip("0").rstrip(".") if isinstance(value, (int, float)) else str(value)


def label(x, y, value, size=16, color=None, anchor="start", weight=400):
    return (f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-weight="{weight}" '
            f'font-size="{size}" fill="{color or STYLE["ink"]}">{esc(value)}</text>')


def rect(x, y, w, h, fill):
    return f'<rect x="{x:.3f}" y="{y:.3f}" width="{w:.3f}" height="{h:.3f}" fill="{fill}"/>'


def clipped(value, n):
    return value if len(value) <= n else value[:n-1] + "…"


def state(row):
    if row is None:
        return "NOT_COMPUTED"
    if row.get("status") in ("NOT_APPLICABLE","NOT_COMPUTED","RESTRICTED","FAILED"):
        return row["status"]
    if row.get("error"):
        return "FAILED"
    status = row.get("status", "COMPUTED")
    if status not in ("COMPUTED", "REGISTERED"):
        return status
    score = row.get("similarity")
    return "COMPUTED" if isinstance(score, (float, int)) and math.isfinite(score) and 0 <= score <= 1 else "NOT_COMPUTED"


def heat_color(value):
    low, high = (242, 248, 246), (10, 93, 94)
    return "#" + "".join(f"{round(a+(b-a)*value):02x}" for a,b in zip(low,high))


def spec_for(research, record, endpoints, matrix, version=VERSION):
    left = record["left"] if matrix else [record["left_id"]]
    right = record["right"] if matrix else [record["right_id"]]
    ids = dict.fromkeys([*left, *right])
    subjects = {key: {k:endpoints[key].get(k) for k in
                      ("id","name","role","grade","source","full_inchikey","identity_hash")}
                for key in ids}
    rows = record["rows"] if matrix else [record]
    cells = [{k:r.get(k) for k in ("id","left_id","right_id","method","rdkit_version","input_key",
                                   "similarity","scaffold_match","status","error")} for r in rows]
    if any(r["method"] != record["method"] for r in cells):
        raise HTTPException(409, "COMPARISON_METHOD_MISMATCH")
    if version not in (LEGACY_VERSION,VERSION):
        raise HTTPException(422,"UNKNOWN_FIGURE_VERSION")
    style=STYLE if version==LEGACY_VERSION else {**STYLE,"descriptor_axes":"native_units_with_limits","delta_domain":"symmetric_max_abs_left_right_and_delta"}
    spec = {"version":version, "style":style, "research_id":str(research), "record_id":record["id"],
            "source_sha256":record["artifact_hash"], "method":record["method"], "left":left,"right":right,
            "subjects":subjects, "cells":cells, "kind":"matrix" if matrix else "pair"}
    if not matrix:
        spec.update(properties=record.get("properties", []), left_scaffold=record.get("left_scaffold"),
                    right_scaffold=record.get("right_scaffold"))
    spec["snapshot_sha256"] = digest(spec)
    return spec


def render_svg(spec, view, drawings=()):
    if view not in (("heatmap",) if spec["kind"] == "matrix" else PAIR_VIEWS):
        raise HTTPException(422,"CHART_VIEW_UNAVAILABLE")
    titles = {"structures":"Molecular structures","scaffolds":"Bemis–Murcko scaffolds",
              "properties":"Physicochemical properties","differences":"Property differences",
              "heatmap":"Molecular similarity"}
    marks = [label(28, 38, titles[view], 26, weight=650)]
    method = METHOD_NAMES.get(spec["method"], spec["method"])
    marks.append(label(28,64,method+"  ·  radius 2, 2048 bits",14))
    names = {i:v["name"] for i,v in spec["subjects"].items()}
    if view == "heatmap":
        left, right = spec["left"], spec["right"]
        col_width = 790 / len(right)
        height = 184 + 51 * len(left)
        by_pair = {(r["left_id"],r["right_id"]):r for r in spec["cells"]}
        for col, key in enumerate(right):
            x = 184 + col_width * (col+.5)
            marks.append(label(x,100,clipped(names[key],max(7,int(col_width/8))),14,anchor="middle"))
        for idx, left_key in enumerate(left):
            y = 112 + 51*idx
            marks.append(label(170,y+28,clipped(names[left_key],19),15,anchor="end"))
            for col, right_key in enumerate(right):
                x = 184+col_width*col
                row = by_pair.get((left_key,right_key))
                status = state(row)
                value = row["similarity"] if status == "COMPUTED" else None
                fill = heat_color(value) if value is not None else "#e9e9ec"
                marks.append("<g><title>"+esc(names[left_key]+" ↔ "+names[right_key]+" · "+status)+"</title>")
                marks.append(rect(x,y,col_width-2,48,fill))
                marks.append(label(x+col_width/2,y+30,number(value) if value is not None else
                                   {"NOT_COMPUTED":"N/C","FAILED":"Failed","RESTRICTED":"Restricted",
                                    "NOT_APPLICABLE":"N/A"}.get(status,"N/A"),14,
                                   "#ffffff" if value is not None and value>.57 else STYLE["ink"],"middle"))
                marks.append("</g>")
        y = height-34
        marks.append(label(28,y+5,"Tanimoto",14))
        for i in range(51):
            marks.append(rect(118+i*3,y-7,3,12,heat_color(i/50)))
        marks.extend([label(105,y+5,"0",13),label(277,y+5,"1",13)])
    else:
        pair=spec["cells"][0]
        if state(pair)!="COMPUTED":
            raise HTTPException(409,pair.get("error") or "COMPARISON_NOT_COMPUTED")
        sides=(spec["left"][0],spec["right"][0])
        for i,key in enumerate(sides):
            x=28+492*i
            color=STYLE["left" if i==0 else "right"]
            marks.extend([rect(x,87,4,38,color), label(x+12,104,clipped(names[key],44),18,color,weight=650),
                          label(x+12,126,spec["subjects"][key]["role"].replace("_"," ").title(),13)])
        if view in ("structures","scaffolds"):
            height=459
            if len(drawings)!=2:
                raise HTTPException(409,"MOLECULE_DEPICTIONS_REQUIRED")
            import xml.etree.ElementTree as ET
            for i,drawing in enumerate(drawings):
                if drawing:
                    # Only locally generated RDKit output is accepted here.
                    inner=ET.fromstring(drawing)
                    inner.set("x",str(12+492*i)); inner.set("y","141")
                    inner.set("width","482"); inner.set("height","276")
                    marks.append(ET.tostring(inner,encoding="unicode"))
                else:
                    marks.append(label(250+i*492,275,"No ring scaffold",17,anchor="middle"))
            summary = ("Tanimoto  "+number(pair["similarity"]) if view=="structures" else
                       {True:"Same scaffold",False:"Different scaffolds",None:"No comparable scaffold"}[pair["scaffold_match"]])
            marks.append(label(28,439,summary,15))
        else:
            props=[p for p in spec["properties"] if isinstance(p["delta"],(float,int))]
            height=180+45*len(props)
            delta=view=="differences"
            marks.append(label(28,153,"Right − left · native units per row" if delta else "Native units per row",14))
            for idx,p in enumerate(props):
                y=185+45*idx
                unit=(" ("+p["unit"]+")") if p["unit"] else ""
                marks.append(label(28,y,p["label"]+unit,15))
                values=[p["delta"]] if delta else [p["left"],p["right"]]
                # Each descriptor uses its own scale, always including zero.
                axis_v2=spec["version"]==VERSION
                extent_values=([p["left"],p["right"],p["delta"]] if axis_v2 and delta else values)
                extent=max(abs(v) for v in extent_values) or 1
                lo,hi=(-extent,extent) if delta else (min(0,*values),max(0,*values))
                if lo==hi: hi=lo+1
                scale=lambda v:400+294*(v-lo)/(hi-lo)
                if axis_v2:
                    marks.extend([label(400,y+16,number(lo),11,color="#536770"),
                                  label(694,y+16,number(hi),11,color="#536770",anchor="end")])
                marks.append(rect(400,y-7,294,2,"#d2dce0"))
                marks.append(rect(scale(0),y-14,1,16,STYLE["ink"]))
                for k,v in enumerate(values):
                    color=STYLE["right" if delta or k else "left"]
                    marks.append(f'<circle cx="{scale(v):.3f}" cy="{y-6+(0 if delta else k*5-3)}" r="5" fill="{color}"/>')
                    marks.append(label(748+k*110,y,number(v),15,color))
    metadata = json.dumps({"view":view,"drawing_sha256":[hashlib.sha256(v.encode()).hexdigest() if v else None for v in drawings],
                           **spec},ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(",",":"))
    root=f'<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="{height}" viewBox="0 0 1000 {height}" role="img">'
    return (root+"<title>"+titles[view]+"</title><metadata>"+esc(metadata)+'</metadata><rect width="100%" height="100%" fill="white"/>'
            +'<g font-family="Arial,sans-serif">'+"".join(marks)+"</g></svg>").encode()


def render_png(svg, timeout=30):
    if not RASTER_SLOT.acquire(timeout=1):
        raise HTTPException(409,"FIGURE_RENDER_BUSY")
    try:
        proc=subprocess.run(["node",str(RASTER)], input=svg, capture_output=True,timeout=timeout,
                            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        if proc.returncode or not proc.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
            raise HTTPException(409,"FIGURE_RENDER_UNAVAILABLE")
        # Preserve the exact source figure hash even outside its evidence archive.
        data=b"SourceSVG_SHA256\x00"+hashlib.sha256(svg).hexdigest().encode()
        def chunk(name, contents):
            return struct.pack(">I",len(contents))+name+contents+struct.pack(">I",zlib.crc32(name+contents)&0xffffffff)
        import xml.etree.ElementTree as ET
        metadata=ET.fromstring(svg).findtext("{http://www.w3.org/2000/svg}metadata")
        science=json.dumps(json.loads(metadata),ensure_ascii=True,separators=(",",":")).encode("ascii")
        extra=chunk(b"tEXt",data)+chunk(b"zTXt",b"ASSIGN_Figure\0\0"+zlib.compress(science))
        return proc.stdout[:33]+extra+proc.stdout[33:]
    except (OSError,subprocess.TimeoutExpired):
        raise HTTPException(409,"FIGURE_RENDER_UNAVAILABLE_OR_TIMEOUT") from None
    finally:
        RASTER_SLOT.release()


def csv_bytes(spec):
    buf=io.StringIO(newline="")
    writer=csv.writer(buf)
    def write(values):
        # Leave numeric cells numeric, quote text that spreadsheets can interpret as formulas.
        writer.writerow([("'"+x if x.lstrip().startswith(("=","+","-","@")) else x)
                         if isinstance(x,str) else x for x in values])
    write(["snapshot_sha256",spec["snapshot_sha256"]])
    write(["method",spec["method"]])
    if spec["kind"]=="matrix":
        write(["left","right","status","Tanimoto","pair_id"])
        for row in spec["cells"]:
            write([spec["subjects"][row[s]]["name"] for s in ("left_id","right_id")]+
                  [state(row),row["similarity"],row["id"]])
    else:
        write(["left","right","Tanimoto","scaffold_match"])
        row=spec["cells"][0]
        write([spec["subjects"][row[s]]["name"] for s in ("left_id","right_id")]+
              [row["similarity"],row["scaffold_match"]])
        write(["property","unit","left","right","right_minus_left"])
        for prop in spec["properties"]:
            write([prop[k] for k in ("label","unit","left","right","delta")])
    return buf.getvalue().encode("utf-8-sig")
