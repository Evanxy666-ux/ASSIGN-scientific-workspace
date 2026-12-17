"""Rigid receptor fits and ligand metrics using original, source-qualified atom instances."""
from collections import defaultdict
from itertools import combinations
import math
import re

import numpy as np
from rdkit import Chem

from .experimental_cif import read_categories
from .geometry_contacts import atom_rows
from .m1_plip import AA

VERSION = "ASSIGN_CANONICAL_CA_KABSCH_V1"
MAX_VOXELS = 8_000_000


def need(ok, code):
    if not ok:
        raise ValueError(code)


def rigid(moving, anchor):
    a=np.asarray(moving, dtype=np.float64)
    b=np.asarray(anchor, dtype=np.float64)
    need(a.ndim==2 and a.shape==b.shape and a.shape[1]==3 and len(a)>=3 and np.isfinite(a).all() and np.isfinite(b).all(), "INVALID_FIT_POINTS")
    ac,bc=a.mean(axis=0),b.mean(axis=0)
    x,y=a-ac,b-bc
    cov=x.T@y
    need(min(np.linalg.matrix_rank(z) for z in (x,y,cov))>=2,"DEGENERATE_CA_CORRESPONDENCE")
    u,s,vt=np.linalg.svd(cov)
    signed=np.eye(3)
    signed[-1,-1]=1 if np.linalg.det(u@vt)>=0 else -1
    r=u@signed@vt
    t=bc-ac@r
    need(np.allclose(r.T@r,np.eye(3),atol=1e-10,rtol=0) and abs(np.linalg.det(r)-1)<1e-10,"INVALID_ROTATION")
    residual=np.linalg.norm(a@r+t-b,axis=1)
    return r,t,residual,s


def pdb_atoms(raw):
    rows=[]
    for model,group,ch,num,ins,res,atom in atom_rows(raw,"pdb"):
        rows.append(dict(group_pdb=group,id=str(atom.serial),type_symbol=atom.element,label_atom_id=atom.name,
                         label_alt_id=atom.alt,label_comp_id=res,label_asym_id=ch,label_entity_id='P'+ch if group=='ATOM' else 'L'+ch,label_seq_id=str(num) if group=="ATOM" else '',
                         pdbx_pdb_ins_code=ins,cartn_x=str(atom.xyz[0]),cartn_y=str(atom.xyz[1]),cartn_z=str(atom.xyz[2]),
                         occupancy=str(atom.occupancy),auth_seq_id=str(num),auth_comp_id=res,auth_asym_id=ch,auth_atom_id=atom.name,
                         pdbx_pdb_model_num=str(model)))
    return rows


def prepared(raw,spec):
    rows=read_categories(raw,{"atom_site"}).get("atom_site",[]) if spec["format"]=="mmcif" else pdb_atoms(raw)
    need(0<len(rows)<=150_000,"STRUCTURE_ATOM_LIMIT")
    points=np.asarray([[float(r["cartn_"+k]) for k in "xyz"] for r in rows])
    need(np.isfinite(points).all(), "NONFINITE_COORDINATE")
    grouped=defaultdict(list)
    ligand=[]
    mapping={s["canonical_position"]:s for s in spec["mapping"]}
    need(len(mapping)==len(spec["mapping"]) and mapping,"DUPLICATE_CANONICAL_POSITION")
    need(len({(s["chain"],s["auth_seq_id"],s["insertion_code"]) for s in mapping.values() if s["auth_seq_id"] is not None})==sum(s["auth_seq_id"] is not None for s in mapping.values()),"AMBIGUOUS_AUTHOR_POSITION")
    li=spec["ligand"]
    for i,row in enumerate(rows):
        if int(row.get("pdbx_pdb_model_num") or 1)!=spec["model"]: continue
        occ=float(row.get("occupancy") or 0)
        need(0<=occ<=1, "INVALID_OCCUPANCY")
        if occ==0 or row["type_symbol"].upper() in {"H","D","T"}: continue
        if row.get("auth_seq_id") in ("",None): continue
        loc=(row["auth_asym_id"],int(row["auth_seq_id"]),row.get("pdbx_pdb_ins_code",""))
        comp=row.get("auth_comp_id") or row["label_comp_id"]
        if loc==(li["chain"],li["auth_seq_id"],li["insertion_code"]) and comp==li["resname"]: ligand.append(i)
        if row["group_pdb"]=="ATOM" and loc[0]==spec["receptor_chain"]: grouped[loc].append(i)
    ca,sites,atoms,excluded={},{},{},{}
    for pos,site in mapping.items():
        local=grouped.get((site["chain"],site["auth_seq_id"],site["insertion_code"]),[])
        sel=[i for i in local if (rows[i].get("auth_atom_id") or rows[i]["label_atom_id"])=="CA"
             and rows[i]["type_symbol"].upper()=="C" and AA.get(rows[i].get("auth_comp_id") or rows[i]["label_comp_id"])==site["aa"]]
        if site.get("excluded_reason") or not sel:
            excluded[pos]=site.get("excluded_reason") or "NO_QUALIFIED_CA"
            continue
        top=max(float(rows[i]["occupancy"]) for i in sel)
        tied=[i for i in sel if abs(float(rows[i]["occupancy"])-top)<1e-8]
        if len(tied)!=1:
            excluded[pos]="AMBIGUOUS_CA_ALTLOC";continue
        i=tied[0];ca[pos]=points[i]
        sites[pos]={**site,"label_seq_id":rows[i].get("label_seq_id"),"label_asym_id":rows[i].get("label_asym_id"),"model":spec["model"],
                    "atom_id":rows[i]["id"],"altloc":rows[i].get("label_alt_id","")}
        atoms[pos]=[j for j in local if (rows[j].get("auth_comp_id") or rows[j]["label_comp_id"])==(rows[i].get("auth_comp_id") or rows[i]["label_comp_id"])
                    and rows[j].get("label_alt_id","") in {"",rows[i].get("label_alt_id","")}]
    names=[rows[i].get("auth_atom_id") or rows[i]["label_atom_id"] for i in ligand]
    need(len(ligand)>0 and len(names)==len(set(names)) and (not li.get("heavy_atoms") or len(names)==li["heavy_atoms"]), "LIGAND_MISSING_OR_AMBIGUOUS")
    return dict(raw=raw,rows=rows,xyz=points,ca=ca,sites=sites,atoms=atoms,excluded=excluded,lig=ligand,mapping=mapping,spec=spec)


def region_6a(reference):
    ligand=reference["xyz"][reference["lig"]]
    return {p for p,idx in reference["atoms"].items() if idx and np.any(np.sum((reference["xyz"][idx,None,:]-ligand[None,:,:])**2,axis=2)<=36)}


def cif_field(value):
    if value is None or value=="":return "."
    value=str(value)
    if re.fullmatch(r"[A-Za-z0-9+:/.,()_-]+",value) and not value.startswith("_") and not value.lower().startswith(("data_","save_","loop_","stop_","global_")):return value
    if "\n" not in value and "'" not in value:return "'"+value+"'"
    if "\n" not in value and '"' not in value:return '"'+value+'"'
    raise ValueError("UNSUPPORTED_CIF_ATOM_FIELD")


def coordinate_cif(structure,xyz):
    rows=structure["rows"]; keys=list(rows[0])
    # Mol* uses PDBx dictionary spelling. Retain structural entity/chain and bond metadata for mmCIF inputs.
    casing={"group_pdb":"group_PDB","cartn_x":"Cartn_x","cartn_y":"Cartn_y","cartn_z":"Cartn_z","pdbx_pdb_ins_code":"pdbx_PDB_ins_code",
            "pdbx_pdb_model_num":"pdbx_PDB_model_num","b_iso_or_equiv":"B_iso_or_equiv"}
    categories=("entity","entity_poly","struct_asym","chem_comp","chem_comp_bond","struct_conf","struct_sheet_range")
    if structure["spec"]["format"]=="mmcif":
        extra=read_categories(structure["raw"],set(categories))
    else:
        chains={(r["label_asym_id"],r["label_entity_id"],r["group_pdb"]) for r in rows}
        extra={"entity":[{"id":e,"type":"polymer" if g=="ATOM" else "non-polymer"} for c,e,g in sorted(chains)],
               "entity_poly":[{"entity_id":e,"type":"polypeptide(L)"} for c,e,g in sorted(chains) if g=="ATOM"],
               "struct_asym":[{"id":c,"entity_id":e} for c,e,g in sorted(chains)]}
    lines=["data_ASSIGN_transformed","#"]
    for category in categories:
        records=extra.get(category,[])
        if not records:continue
        # Preserve dictionary identity fields useful to Mol*. Skip prose fields with multiline CIF syntax.
        cols=[k for k in records[0] if all("\n" not in str(row.get(k,"")) and not ("'" in str(row.get(k,"")) and '"' in str(row.get(k,""))) for row in records)]
        if not cols:continue
        lines.extend(["loop_",*["_"+category+"."+casing.get(k,k) for k in cols]])
        lines.extend(" ".join(cif_field(row.get(k)) for k in cols) for row in records)
        lines.append("#")
    lines.extend(["loop_",*["_atom_site."+casing.get(k,k) for k in keys]])
    keys_xyz={k:i for i,k in enumerate(("cartn_x","cartn_y","cartn_z"))}
    for row,point in zip(rows,xyz):
        lines.append(" ".join(f"{point[keys_xyz[k]]:.6f}" if k in keys_xyz else cif_field(row.get(k)) for k in keys))
    return ("\n".join([*lines,"#",""])).encode("utf-8")


def masks(xyz, elements,spacing,max_voxels=MAX_VOXELS):
    table=Chem.GetPeriodicTable()
    radii=[]
    for names in elements:
        r=np.asarray([table.GetRvdw(str(e).capitalize()) for e in names])
        need(np.all(r>0) and np.isfinite(r).all(),"UNSUPPORTED_VDW_RADIUS")
        radii.append(r)
    low=np.min([np.min(p-v[:,None],axis=0) for p,v in zip(xyz,radii)],axis=0)
    high=np.max([np.max(p+v[:,None],axis=0) for p,v in zip(xyz,radii)],axis=0)
    origin=np.floor(low/spacing)*spacing
    shape=[int(math.ceil((v-o)/spacing))+1 for v,o in zip(high,origin)]
    n=math.prod(shape)
    params={"spacing_angstrom":spacing,"origin_angstrom":origin.tolist(),"shape":shape,"voxels":n,
            "radii":"RDKit periodic table GetRvdw","sample_point":"origin+i*spacing (grid point as voxel centre)"}
    if n>max_voxels:return None,dict(params,status="GRID_LIMIT")
    result=[]
    for pts,rlist in zip(xyz,radii):
        mask=np.zeros(shape,dtype=bool)
        for point,radius in zip(pts,rlist):
            lo=np.maximum(0,np.ceil((point-radius-origin)/spacing).astype(int))
            hi=np.minimum(shape,np.floor((point+radius-origin)/spacing).astype(int)+1)
            sl=tuple(slice(l,h) for l,h in zip(lo,hi))
            delta=[origin[k]+np.arange(lo[k],hi[k])*spacing-point[k] for k in range(3)]
            mask[sl] |= (delta[0][:,None,None]**2+delta[1][None,:,None]**2+delta[2][None,None,:]**2)<=radius**2
        result.append(mask)
    return result,dict(params,status="COMPUTED")


def mapped_positions(mapped, ligand_sdf, structure, transformed):
    # Bind the edit graph to its actual posed SDF, then SDF coordinates to the PDB instance.
    model=Chem.MolFromMolBlock(ligand_sdf.decode("utf-8").split("$$$$")[0],removeHs=True)
    ref=Chem.MolFromSmiles(mapped)
    if model is None or ref is None or not model.GetNumConformers():return None
    ids=[a.GetAtomMapNum() for a in ref.GetAtoms()]
    if min(ids,default=0)<1 or len(set(ids))!=len(ids):return None
    for a in ref.GetAtoms(): a.SetAtomMapNum(0)
    if model.GetNumAtoms()!=ref.GetNumAtoms() or Chem.MolToInchiKey(model)!=Chem.MolToInchiKey(ref):return None
    matches=model.GetSubstructMatches(ref,useChirality=True,uniquify=False,maxMatches=129)
    if not 1<=len(matches)<=128:return None
    sdfxyz=np.asarray(model.GetConformer().GetPositions())
    inds=structure["lig"]; orig=structure["xyz"][inds]
    if len(inds)!=len(sdfxyz):return None
    dist=np.linalg.norm(sdfxyz[:,None,:]-orig[None,:,:],axis=2)
    close=dist<=0.002
    if not np.all(close.sum(0)==1) or not np.all(close.sum(1)==1):return None
    loc=np.argmax(close,axis=1)
    for i,j in enumerate(loc):
        if model.GetAtomWithIdx(i).GetSymbol().upper()!=structure["rows"][inds[j]]["type_symbol"].upper():return None
    return [{atom_map:(model.GetAtomWithIdx(mi).GetAtomicNum(),transformed[inds[loc[mi]]]) for atom_map,mi in zip(ids,match)} for match in matches]


def analysis(structures,anchor_id,mode,region_source,spatial,edges,ligand_assets):
    anchor=structures[anchor_id]
    sets={k:set(v["ca"]) for k,v in structures.items()}
    region=region_6a(structures[region_source]) if mode=="POCKET" else set.union(*sets.values())
    common=set.intersection(*sets.values()) & region
    common={p for p in common if len({v["sites"][p]["aa"] for v in structures.values()})==1}
    scope=sorted(common)
    ca_ids,transformed,records={},{},{}
    for key,s in structures.items():
        pair=sorted(p for p in sets[key]&sets[anchor_id]&region if s["sites"][p]["aa"]==anchor["sites"][p]["aa"])
        ca_ids[key]=pair
        if key==anchor_id:r,t,res,sv=np.eye(3),np.zeros(3),np.zeros(len(pair)),np.array([])
        else:
            r,t,res,sv=rigid([s["ca"][p] for p in pair],[anchor["ca"][p] for p in pair])
        transformed[key]=s["xyz"]@r+t
        common_res=[float(np.linalg.norm(s["ca"][p]@r+t-anchor["ca"][p])) for p in scope]
        overall_domain=set(s["mapping"])|set(anchor["mapping"])
        excl=[{"canonical_position":p,"moving":s["excluded"].get(p),"anchor":anchor["excluded"].get(p),
               "reason":"OUTSIDE_FROZEN_REGION" if p not in region else "UNMATCHED_OR_AMINO_ACID_MISMATCH"}
              for p in sorted(overall_domain-set(pair))]
        records[key]={"rotation":r.tolist(),"translation":t.tolist(),"rmsd_angstrom":float(np.sqrt(np.mean(res**2))) if key!=anchor_id else None,
             "residual_angstrom":res.tolist(),"singular_values":sv.tolist(),"common_scope_residual_angstrom":common_res,
             "fit_count":len(pair),"scope_count":len(overall_domain),"coverage":len(pair)/len(overall_domain),
             "display_sites":[[v["chain"],v["auth_seq_id"],v["insertion_code"],p] for p,v in sorted(s["sites"].items())],
             "fitted_sites":[{"canonical_position":p,"moving":s["sites"][p],"anchor":anchor["sites"][p]} for p in pair],
             "excluded":excl}
    rank=min([np.linalg.matrix_rank(np.array([v["ca"][p] for p in scope])-np.mean([v["ca"][p] for p in scope],axis=0)) for v in structures.values()]) if len(scope)>=3 else 0
    usable=len(scope)>=3 and rank>=2
    metrics=[];grids=[]
    keys=sorted(structures)
    if spatial and usable:
        from rdkit import rdBase
        ligand_xyz=[transformed[k][structures[k]["lig"]] for k in keys]
        elements=[[structures[k]["rows"][i]["type_symbol"] for i in structures[k]["lig"]] for k in keys]
        pairs=list(combinations(range(len(keys)),2))
        metrics=[{"left":keys[i],"right":keys[j],"frame":"SHARED_ANCHOR","pairwise_optimal_fit_rmsd":None,
                  "centroid_distance_angstrom":float(np.linalg.norm(ligand_xyz[i].mean(0)-ligand_xyz[j].mean(0))),
                  "occupancy":{},"mapped_rmsd_angstrom":None,"mapping_status":"NO_VERIFIED_ATOM_CORRESPONDENCE"} for i,j in pairs]
        for spacing in (0.5,0.25):
            stored,grid=masks(ligand_xyz,elements,spacing)
            grids.append(dict(grid,rdkit_version=rdBase.rdkitVersion))
            for m,(i,j) in zip(metrics,pairs):
                if stored is None:
                    m["occupancy"][str(spacing)]={"status":"GRID_LIMIT","value":None}
                    continue
                union=int(np.count_nonzero(stored[i]|stored[j]))
                inter=int(np.count_nonzero(stored[i]&stored[j]))
                m["occupancy"][str(spacing)]={"status":"COMPUTED" if union else "EMPTY_UNION","intersection_voxels":inter,"union_voxels":union,"value":inter/union if union else None}
        for e in edges:
            left,right=e["parent_pose"],e["child_pose"]
            m=next((m for m in metrics if {m["left"],m["right"]}=={left,right}),None)
            if m is None or not all(e.get(k) for k in ("parent_mapped","child_mapped")):continue
            a=mapped_positions(e["parent_mapped"],ligand_assets[left],structures[left],transformed[left])
            b=mapped_positions(e["child_mapped"],ligand_assets[right],structures[right],transformed[right])
            if a and b:
                idx=sorted(i for i in a[0].keys()&b[0].keys() if a[0][i][0]==b[0][i][0])
                if idx:
                    scores=[float(np.sqrt(np.mean(np.sum((np.asarray([u[i][1] for i in idx])-np.asarray([v[i][1] for i in idx]))**2,axis=1))))
                            for u in a for v in b]
                    m.update(mapped_rmsd_angstrom=min(scores),mapping_status="RECORDED_EDIT_MAP_SYMMETRY_MINIMUM_NO_REFIT",
                             retained_atom_maps=idx,parent_heavy_atoms=len(a[0]),child_heavy_atoms=len(b[0]),
                             symmetry_equivalent_correspondences=len(scores),atom_map_source_sha256=e.get("sha256"))

    result={"method_version":VERSION,"convention":"row xyz @ rotation + translation","anchor_id":anchor_id,"mode":mode,
            "region_source":region_source if mode=="POCKET" else None,"pocket_region_angstrom":6.0 if mode=="POCKET" else None,
            "region_positions":sorted(region),"common_ca_positions":scope,"common_ca_count":len(scope),"common_ca_rank":int(rank),
            "common_framespace_status":"GEOMETRICALLY_SUPPORTED_REVIEW_COVERAGE" if usable else "INSUFFICIENT_GROUP_SUPPORT",
            "fit_sets_differ":len({tuple(v) for k,v in ca_ids.items() if k!=anchor_id})>1,"members":records,"grids":grids,"spatial_metrics":metrics}
    return result,{k:coordinate_cif(structures[k],xyz) for k,xyz in transformed.items()}
