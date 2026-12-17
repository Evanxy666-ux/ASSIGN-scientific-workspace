"""Versioned comparison of a frozen, registered molecular edit. Runs exclusively in the RDKit environment."""
import base64
from collections import Counter
import math
from xml.etree import ElementTree as ET
from io import BytesIO

from rdkit import Chem
from rdkit.Chem import rdDepictor
from rdkit.Chem.Draw import rdMolDraw2D
from rdkit.Geometry import Point2D

from . import byok_chemistry
from .m1_chemistry import parse_smiles

METHOD = "ASSIGN_MAPPED_COMPARISON_V1"
PROPERTIES = (
    ("Formula","Molecular formula",""), ("MW","Molecular weight","Da"),
    ("ExactMW","Exact molecular weight","Da"), ("cLogP","Calculated logP",""),
    ("TPSA","Topological polar surface area","Å²"), ("HBD","Hydrogen bond donors",""),
    ("HBA","Hydrogen bond acceptors",""), ("RotatableBonds","Rotatable bonds",""),
    ("QED","QED",""), ("FormalCharge","Formal charge","e"), ("HeavyAtomCount","Heavy atoms",""),
)
COLORS = {"ADDED":(0.12,0.65,0.52), "DELETED":(0.88,0.40,0.22), "MODIFIED":(0.36,0.49,0.85)}
SIGNS = {"ADDED":"+", "DELETED":"-", "MODIFIED":"~"}
W,H = 1200,700


def kind(before, after):
    if before is None:
        return "ADDED"
    if after is None:
        return "DELETED"
    return "MODIFIED" if before != after else "NEIGHBOR"


def composition(mol):
    return Counter((a.GetSymbol() if a.GetIsotope()==0 else f"[{a.GetIsotope()}{a.GetSymbol()}]")
                   for a in Chem.AddHs(mol).GetAtoms())


def properties(fresh, frozen, mols):
    rows = []
    counts = [composition(m) for m in mols]
    for key, label, unit in PROPERTIES:
        a,b = [fresh[side]["descriptors"][key] for side in ("parent","child")]
        for value,side in ((a,"parent"),(b,"child")):
            recorded = frozen[side]["descriptors"][key]
            if key == "Formula":
                ok = value == recorded
            else:
                ok = math.isclose(value, recorded, rel_tol=1e-10, abs_tol=1e-10)
            if not ok:
                raise ValueError("FROZEN_DESCRIPTOR_MISMATCH")
        delta = b-a if key != "Formula" else ", ".join(
            f"{n:+d} {element}" for element in sorted(set(counts[0])|set(counts[1]))
            if (n:=counts[1][element]-counts[0][element]) != 0) or "0"
        rows.append({"key":key,"label":label,"unit":unit,"parent":a,"derivative":b,"delta":delta})
    return rows


def draw(mol, atom_index, edits, limits, raster):
    drawer = rdMolDraw2D.MolDraw2DCairo(W,H) if raster else rdMolDraw2D.MolDraw2DSVG(W,H)
    opts=drawer.drawOptions()
    opts.fixedFontSize=23
    opts.bondLineWidth=2.0
    opts.padding=0.035
    opts.annotationFontScale=0.76
    drawer.SetScale(W,H,*limits)
    labelled=Chem.Mol(mol)
    atoms,bonds={},{}
    for a in edits["atoms"]:
        index=atom_index.get(a["map_id"])
        if index is not None and a["kind"] in COLORS:
            atoms[index]=COLORS[a["kind"]]
            labelled.GetAtomWithIdx(index).SetProp("atomNote",f'{SIGNS[a["kind"]]}{a["map_id"]}')
    for edge in edits["bonds"]:
        i,j=[atom_index.get(n) for n in edge["maps"]]
        if i is not None and j is not None:
            bond=labelled.GetBondBetweenAtoms(i,j)
            if bond:
                bonds[bond.GetIdx()]=COLORS[edge["kind"]]
                bond.SetProp("bondNote",SIGNS[edge["kind"]])
    drawer.DrawMolecule(labelled,highlightAtoms=list(atoms),highlightBonds=list(bonds),
                        highlightAtomColors=atoms,highlightBondColors=bonds)
    drawer.FinishDrawing()
    return drawer.GetDrawingText(), {key: drawer.GetDrawCoords(i) for key, i in atom_index.items()}


def aligned(mols, receipt):
    parent,child=mols
    mapping=receipt["atom_mapping"]
    pairs=[(a["parent_index"],a["child_index"]) for a in mapping]
    if not pairs:
        raise ValueError("NO_SHARED_ATOMS")
    rdDepictor.Compute2DCoords(parent,canonOrient=True)
    rdDepictor.GenerateDepictionMatching2DStructure(child,parent,pairs)
    pconf,cconf=parent.GetConformer(),child.GetConformer()
    residual=max((pconf.GetAtomPosition(i)-cconf.GetAtomPosition(j)).Length() for i,j in pairs)
    if residual>0.001:
        raise ValueError("SHARED_GEOMETRY_MISMATCH")
    coords=[tuple(p) for m in mols for p in m.GetConformer().GetPositions()]
    xmin=min(p[0] for p in coords)-1.0
    xmax=max(p[0] for p in coords)+1.0
    ymin=min(p[1] for p in coords)-1.0
    ymax=max(p[1] for p in coords)+1.0
    indices=[{a["map_id"]:a[side] for a in mapping+receipt["changed_atoms"] if a[side] is not None}
             for side in ("parent_index","child_index")]
    return indices,(Point2D(xmin,ymin),Point2D(xmax,ymax)),round(residual,8)


def sdf(mol,identity):
    copy=Chem.Mol(mol)
    if copy.GetNumConformers()==0:
        rdDepictor.Compute2DCoords(copy)
    block=Chem.MolToMolBlock(copy,includeStereo=True)
    restored=Chem.MolFromMolBlock(block,sanitize=True,removeHs=False,strictParsing=True)
    if (restored is None or restored.GetConformer().Is3D() or
        Chem.MolToInchiKey(restored)!=identity["full_inchikey"] or
        Chem.MolToSmiles(restored,True)!=identity["canonical_isomeric_smiles"]):
        raise ValueError("DERIVATIVE_SDF_IDENTITY_MISMATCH")
    return block+"$$$$\n"


def pair_image(images, raster):
    if raster:
        from PIL import Image, ImageDraw
        combined=Image.new("RGB",(2*W,H+50),"white")
        pen=ImageDraw.Draw(combined)
        for i,raw in enumerate(images):
            with Image.open(BytesIO(raw)) as component:
                combined.paste(component.convert("RGB"),(W*i,50))
            pen.text((24+W*i,12),("Parent","Derivative")[i],fill="black",font_size=25)
        result=BytesIO()
        combined.save(result,format="PNG",dpi=(300,300))
        return result.getvalue()
    ns="http://www.w3.org/2000/svg"
    ET.register_namespace("",ns)
    outer=ET.Element(f"{{{ns}}}svg",{"width":str(2*W),"height":str(H+50),"viewBox":f"0 0 {W*2} {H+50}"})
    for i,raw in enumerate(images):
        ET.SubElement(outer,f"{{{ns}}}text",{"x":str(24+W*i),"y":"34","font-size":"25"}).text=("Parent","Derivative")[i]
        inner=ET.fromstring(raw)
        # Distinct RDKit drawings carry the same CSS class names, with no cross-panel ID references.
        inner.set("x",str(W*i))
        inner.set("y","50")
        outer.append(inner)
    return ET.tostring(outer,encoding="utf-8")


def compare(req):
    frozen=req["frozen"]
    fresh=byok_chemistry.edit({"smiles":req["smiles"],"proposal":req["proposal"],
                              "expected_map_sha256":frozen["map_sha256"]})
    keys=("atom_mapping","changed_atoms","changed_bonds","stereo","operations","parent_identity_hash","child_identity_hash")
    if any(frozen[k]!=fresh[k] for k in keys):
        raise ValueError("FROZEN_EDIT_MISMATCH")
    for side in ("parent","child"):
        if any(frozen[side]["identity"][k]!=fresh[side]["identity"][k]
               for k in ("canonical_isomeric_smiles","full_inchikey","identity_hash")):
            raise ValueError("FROZEN_IDENTITY_MISMATCH")
    mols=[parse_smiles(req["smiles"]),parse_smiles(fresh["child"]["identity"]["canonical_isomeric_smiles"])]
    rows=properties(fresh,frozen,mols)
    edits={g:[{**a,"kind":kind(a["before"],a["after"])} for a in fresh[k]]
           for g,k in (("atoms","changed_atoms"),("bonds","changed_bonds"))}
    if "export" in req and req["export"]=="derivative.sdf":
        return {"text":sdf(mols[1],fresh["child"]["identity"])}
    try:
        indices,bounds,residual=aligned(mols,fresh)
    except (RuntimeError,ValueError) as exc:
        if req.get("export") in {"comparison.svg","comparison.png"}:
            raise ValueError("ALIGNMENT_UNAVAILABLE") from exc
        alignment={"status":"UNAVAILABLE","reason":"ALIGNMENT_UNAVAILABLE"}
    else:
        raster=req.get("export")=="comparison.png"
        rendered=[draw(m,table,edits,bounds,raster) for m,table in zip(mols,indices)]
        images=[r[0] for r in rendered]
        left,right=rendered[0][1],rendered[1][1]
        pixel_error=max((left[key]-right[key]).Length() for key in left.keys() & right.keys())
        if pixel_error>0.5:
            raise ValueError("DISPLAY_ALIGNMENT_MISMATCH")
        if req.get("export") in {"comparison.svg","comparison.png"}:
            return {"base64":base64.b64encode(pair_image(images,raster)).decode("ascii")}
        alignment={"status":"VERIFIED","parent_svg":images[0],"child_svg":images[1],
                   "mapped_atoms":len(fresh["atom_mapping"]),"max_shared_distance":residual,"max_pixel_error":round(pixel_error,6)}
    return {"method":METHOD,"properties":rows,"edits":edits,"alignment":alignment}
