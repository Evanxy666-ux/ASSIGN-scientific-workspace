"""Prepare verified structural geometry in an isolated media environment, never in the app."""
import json
from collections import Counter
from zipfile import ZipFile
import numpy as np
import gemmi
from rdkit import Chem
from scipy.ndimage import gaussian_filter
from scipy.spatial import cKDTree
from skimage.measure import marching_cubes
from showcase_evidence import QA, STUDY, SOURCE, PINS, check, sha

OUT = QA / "structures"
PARENT = "89380218"
EDIT = "6e326badc3f1c89f702d9e3f02c9d676d8d62cbb9119ba9ed4d6eaa39363975c"
REF = "d1ef7fb02cb479402dff5fb3b65fb740c9257d0114e41a20de7dfadca2a91c04"
TM = [(23,48),(54,83),(86,125),(136,159),(177,215),(221,260),(266,295)]
MOL = [PARENT,PARENT+"-R5",PARENT+"-SC1","PPTN"]
A = np.asarray


def verified():
    OUT.mkdir(exist_ok=True)
    for lang,digest in PINS.items():
        check(sha((SOURCE/(lang+".zip")).read_bytes()) == digest, "Export changed")
    with ZipFile(SOURCE/"en.zip") as z:
        manifest = json.loads(z.read("manifest.json"))["files"]
        check(len(manifest)==734 and set(manifest)==set(z.namelist())-{"manifest.json"}, "Incomplete manifest")
        blobs = {}
        for name,digest in manifest.items():
            b = z.read(name)
            check(sha(b)==digest, "Member digest mismatch")
            if name.startswith("evidence/"):
                check(name=="evidence/"+digest, "Mislabeled evidence")
                blobs[digest] = b
        s = json.loads(z.read("snapshot.json"))
    check(s["research_id"]==STUDY, "Study mismatch")
    counts = Counter()
    for digest,b in blobs.items():
        ext = "cif" if b.startswith(b"data_model") else "mol" if b"V2000" in b[:300] else None
        if ext:
            counts[ext] += 1
            (OUT/(digest+"."+ext)).write_bytes(b)
    check(counts=={"cif":64,"mol":13}, "Missing molecular evidence")
    ref = json.loads(blobs[REF])
    check(sha((OUT/"9J0I.cif").read_bytes())==ref["source_sha256"] and ref["pose_label"].startswith("9J0I"), "Reference mismatch")
    return s,blobs,ref


def unit(v):
    return v/np.linalg.norm(v)


def kabsch(x, y):
    a,b = x.mean(0),y.mean(0)
    u,_,vt = np.linalg.svd((x-a).T@(y-b))
    rot = u@np.diag([1,1,np.sign(np.linalg.det(u@vt))])@vt
    check(np.linalg.det(rot)>.999, "Reflected coordinates")
    return lambda p:(A(p)-a)@rot+b


def positions(atoms):
    return np.array([list(a.pos) for a in atoms])


def encode_mol(m, xyz):
    check(len(xyz)==m.GetNumAtoms(), "Atom count")
    graph = Chem.Mol(m)
    Chem.Kekulize(graph, clearAromaticFlags=True)
    bonds = [[b.GetBeginAtomIdx(), b.GetEndAtomIdx(),int(b.GetBondType())] for b in graph.GetBonds()]
    for i,j,n in bonds:
        check(1.05<np.linalg.norm(xyz[i]-xyz[j])<1.94, f"Unexpected bond {i}-{j}")
    return dict(xyz=xyz, symbols=[a.GetSymbol() for a in m.GetAtoms()], bonds=bonds)


def stereo(m,xyz):
    mol = Chem.Mol(m)
    mol.RemoveAllConformers()
    conf = Chem.Conformer(len(xyz))
    for i,p in enumerate(xyz):
        conf.SetAtomPosition(i,p.tolist())
    mol.AddConformer(conf)
    Chem.AssignStereochemistryFrom3D(mol, replaceExistingTags=True)
    return Chem.FindMolChiralCenters(mol,includeUnassigned=False,useLegacyImplementation=False)


def deposited(block,lig):
    names = [a.name for a in lig]
    mol = Chem.RWMol()
    for a in lig:
        mol.AddAtom(Chem.Atom(a.element.name))
    for r in block.find("_chem_comp_bond.",["comp_id","atom_id_1","atom_id_2","value_order"]):
        comp,i,j,n = [gemmi.cif.as_string(x) for x in r]
        if comp=="UGA" and i in names and j in names:
            mol.AddBond(names.index(i),names.index(j),{"sing":Chem.BondType.SINGLE,"doub":Chem.BondType.DOUBLE}[n.lower()])
    m = mol.GetMol()
    Chem.SanitizeMol(m)
    xyz = positions(lig)
    cip = {names[i]:code for i,code in stereo(m,xyz)}
    check(cip["C4D"]=="R" and "F" not in [a.element.name for a in lig], "UGA stereochemistry")
    return m,xyz,names,cip


def contour(xyz, orient):
    path = OUT/"emd_61055.map.gz"
    meta = json.loads((OUT/"EMD-61055.json").read_bytes())
    desc = meta["map"]
    check("9j0i" in str(meta).lower() and desc["file"]==path.name, "Map identity")
    level = next(c["level"] for c in desc["contour_list"]["contour"] if c["primary"])
    check(sha(path.read_bytes())=="ba87102eeac270f9fecb36d53f1d57bcd17296a60329fa42f37ea25114c0eace","Map digest")
    ccp = gemmi.read_ccp4_map(str(path), setup=True)
    grid = ccp.grid
    raw = A(grid)
    check(raw.shape==(320,320,320) and abs(grid.unit_cell.a-266.24)<.01 and level==.36, "Map frame")
    check(abs(raw.std()-desc["statistics"]["std"])<1e-5, "Map integrity")
    pitch = grid.unit_cell.a/grid.nu
    low,high = (xyz.min(0)/pitch-7).astype(int),(xyz.max(0)/pitch+8).astype(int)
    v,f,*_ = marching_cubes(raw[tuple(map(slice,low,high))],level)
    p = (v+low)*pitch
    dist = cKDTree(xyz).query(p)[0]
    f = f[np.max(dist[f],1)<2.4]
    check(len(f)>120, "Empty experimental isomesh")
    return dict(xyz=orient(p),faces=f), dict(id="EMD-61055",sha256=sha(path.read_bytes()),level=level,
        source="https://www.ebi.ac.uk/emdb/EMD-61055", triangles=len(f),zone_angstrom=2.4)


def surface(atoms, transform):
    # Zero level of the union of atom-specific solvent-accessible spheres.
    xyz = transform(positions(atoms))
    rad = A([a.element.vdw_r+1.4 for a in atoms])
    step = .65
    low = xyz.min(0)-5.
    grid = np.full(np.ceil((xyz.max(0)+5.-low)/step).astype(int),6.,dtype="f")
    for p,r in zip((xyz-low)/step,rad):
        lo,hi = (p-7).astype(int),(p+8).astype(int)
        x,y,z = np.ogrid[tuple(map(slice,lo,hi))]
        cell = grid[tuple(map(slice,lo,hi))]
        np.minimum(cell, np.sqrt((x-p[0])**2+(y-p[1])**2+(z-p[2])**2)*step-r,out=cell)
    v,f,*_ = marching_cubes(gaussian_filter(grid,.65),0)
    return dict(xyz=v*step+low,faces=f)


def protein(chain):
    residues = [r for r in chain if r.find_atom("CA","*")]
    return {r.seqid.num:r for r in residues}


def ca(res):
    return {k:A(list(v.find_atom("CA","*").pos)) for k,v in res.items()}


def cartoon(res,transform,domain=False):
    points = ca(res)
    # Retain resolved loops, break the ribbon across missing positions.
    helix = TM+[(299,311)]
    rows = []
    for k,r in res.items():
        if not domain and not 20<=k<=311:continue
        idx = next((i+1 for i,(a,b) in enumerate(helix) if a<=k<=b),0)
        if domain:idx = 0
        xyz = positions([r.find_atom(n,"*") for n in ("CA","C","O")])
        rows.append([k,idx,*transform(xyz)])
    return rows


def environment(res,transform,hits):
    atoms = [a for r in res.values() for a in r if a.element.name!="H"]
    lines = []
    for k in hits:
        r = list(res[k])
        xyz = positions(r)
        for i,j in sorted(cKDTree(xyz).query_pairs(1.92)):
            if np.linalg.norm(xyz[i]-xyz[j])<r[i].element.covalent_r+r[j].element.covalent_r+.38:
                lines.append([*transform(xyz[[i,j]]),r[i].element.name,r[j].element.name,k])
    return dict(cartoon=cartoon(res,transform),surface=surface(atoms,transform),side=lines)


def prepare():
    s,blobs,ref = verified()
    strings = {m["name"]:m["smiles"] for m in s["molecules"]}
    models = {n:Chem.MolFromSmiles(strings[n]) for n in MOL}
    chiral = {n:Chem.FindMolChiralCenters(m,useLegacyImplementation=False) for n,m in models.items()}
    check(all(chiral[k]==[(2,"S")] for k in MOL[:3]) and not chiral["PPTN"],"Unexpected stereocentre")
    sdf = [s["queries"][0]["sdf_sha256"]]+[s["campaign"]["items"][i]["qc"]["sdf_sha256"] for i in (7,0)]
    for name,h in zip(MOL,sdf):
        m = Chem.MolFromMolBlock(blobs[h].decode())
        check(Chem.MolToInchiKey(m)==Chem.MolToInchiKey(models[name]),"SDF identity")
    edit = json.loads(blobs[EDIT])
    m1,m2 = [models[k] for k in MOL[:2]]
    diff = [i for i,(a,b) in enumerate(zip(m1.GetAtoms(),m2.GetAtoms())) if a.GetSymbol()!=b.GetSymbol()]
    check(diff==[42] and edit["atom_index"]==42 and len(edit["atom_mapping"])==51 and
          m1.GetAtomWithIdx(42).GetTotalNumHs()==1 and m2.GetAtomWithIdx(42).GetSymbol()=="N"
          and all(m.GetAtomWithIdx(42).GetIsAromatic() for m in (m1,m2)), "R5 edit mismatch")
    path = OUT/"9J0I.cif"
    block = gemmi.cif.read(str(path)).sole_block()
    check(block.name=="9J0I" and "EMD-61055" in path.read_text(), "PDB identity")
    crystal = gemmi.make_structure_from_block(block)
    crystal.merge_chain_parts()
    chain = crystal[0]["R"]
    res = protein(chain)
    lig = next(r for r in chain if r.name=="UGA" and r.seqid.num==401)
    m,xyz,names,cip = deposited(block,lig)
    print("Verified centres",chiral,cip,flush=True)
    refca = ca(res)
    ends = A([[refca[k] for k in (i,j)] for i,j in TM])
    centre = ends.mean((0,1))
    y = unit(np.mean([(a-b)*(-1)**i for i,(a,b) in enumerate(ends)],0))
    check((xyz.mean(0)-centre)@y>0, "Inverted receptor")
    x = unit(np.cross(y,[1.,0.,0.]))
    axes = A([x,y,np.cross(x,y)]).T
    def orient(p):return (A(p)-centre)@axes
    bound = encode_mol(m,orient(xyz))
    bound["mark"] = names.index("C4D")
    mesh,em = contour(xyz,orient)
    print("Map",em,flush=True)
    groups = {(g["accession"],g["name"]):g for g in s["groups"]}
    parent = groups["Q15391",PARENT]
    hits = parent["consensus"]
    structures = dict()
    nine = environment(res,orient,[k for k in hits if k in res])
    nine.update(ligand=bound,mesh=mesh)
    align = []
    poses = []
    first = None
    contacts = []
    counts = Counter()
    polar = []
    for accession,name in [("Q15391",n) for n in MOL]+[("P29317",PARENT)]:
        g = groups[accession,name]
        check(Chem.MolToInchiKey(models[name])==g["full_inchikey"],"InChIKey mismatch")
        key = name if accession=="Q15391" else accession
        structures[key] = []
        for ix,seed in enumerate(g["seeds"]):
            d = json.loads(blobs[seed["distance_sha256"]])
            h = d["input_hashes"]["coordinates"]
            qc = json.loads(blobs[seed["qc"]])
            check(h==qc["pose_sha256"] and seed["stereo"]=="PASS" and seed["seed"]==qc["seed"],"Pose mismatch")
            structures[key].append({k:seed[k] for k in ("seed","pose_id","run_id","distance_sha256","qc")}|dict(sha256=h))
            if ix and (name!=PARENT or accession!="Q15391"):continue
            model = gemmi.read_structure(str(OUT/(h+".cif")))[0]
            rec = protein(model["A"])
            ll = list(model["B"][0])
            mol = models[name]
            check([a.element.name for a in ll]==[a.GetSymbol() for a in mol.GetAtoms()],"Ligand order")
            px = positions(ll)
            check(stereo(mol,px)==chiral[name],"Conformer chirality mismatch")
            if accession!="Q15391":
                domain = cartoon(rec,lambda p:p-positions([r.find_atom("CA","*") for r in rec.values()]).mean(0),True)
                continue
            coords = ca(rec)
            if first is None:
                common = sorted(refca.keys()&coords.keys())
                fit = kabsch(A([coords[k] for k in common]),orient([refca[k] for k in common]))
                first = fit(list(coords.values()))
            aligned = kabsch(A(list(coords.values())),first)
            ligand = encode_mol(mol,aligned(px))
            if name==PARENT:
                check(len(coords)==338, "Missing receptor C-alpha")
                rms = np.sqrt(np.mean(np.sum((aligned(list(coords.values()))-first)**2,axis=1)))
                align.append(dict(seed=seed["seed"],n=338,rmsd=float(rms)))
                poses.append(ligand)
                if ix==0: base = environment(rec,aligned,hits)
                for r in d["rows"]:
                    if r["states"]["4.0"]!="OBSERVED_CONTACT": continue
                    k = r["canonical_position"]
                    counts[k]+=1
                    if k not in hits: continue
                    a,b = aligned([r["protein_xyz"],r["ligand_xyz"]])
                    dist = np.linalg.norm(a-b)
                    check(abs(dist-r["distance_angstrom"])<1e-4 and dist<=4.,"False contact")
                    check(np.min(np.linalg.norm(aligned(positions(rec[k]))-a,axis=1))<.001
                          and np.min(np.linalg.norm(ligand["xyz"]-b,axis=1))<.001,"Ray endpoint mismatch")
                    if seed["seed"]==29:contacts.append([a,b,k])
                    if ix==0 and k in (102,249,253,277):polar.append([a,b,k])
            elif name==MOL[1]:
                probe = environment(rec,aligned,[])
                probe["ligand"] = ligand
    check(sorted(k for k,v in counts.items() if v>=3)==hits and len(contacts)==25 and len(polar)==4,"Contact consensus")
    check([row["seed"] for row in align]==[17,29,43,53,71],"Seed order")
    parent_m,child_m = [Chem.MolFromMolBlock(blobs[h].decode()) for h in sdf[:2]]
    ring = next(list(r) for r in m1.GetRingInfo().AtomRings() if 42 in r and len(r)==6)
    def ordered(mol,graph):
        idx=mol.GetSubstructMatch(graph,useChirality=True)
        check(len(idx)==51,"SDF graph mapping")
        return mol.GetConformer().GetPositions()[list(idx)]
    a,b = ordered(parent_m,m1),ordered(child_m,m2)
    def facing(p):
        mid = p[ring].mean(0)
        up = unit(p[42]-mid)
        normal = unit(np.cross(up,p[ring[0] if ring[0]!=42 else ring[1]]-mid))
        if (p.mean(0)-mid)@normal>0:normal*=-1
        return (p-mid)@A([np.cross(up,normal),up,normal]).T
    a = facing(a)
    b = kabsch(b[ring],a[ring])(b)
    data = dict(ref=nine,base=base,probe=probe,poses=poses,contacts=contacts,polar=polar,domain=domain,
                edit=[encode_mol(m1,a),encode_mol(m2,b)],ring=ring)
    source = dict(study=STUDY,exports=PINS,verified_members=734,experimental=dict(distance=REF,
        coordinates=ref["source_sha256"],source="Isolated artifact store pinned by en.zip", ligand="UGA R401",
        centres=cip,map=em),poses=structures,sdf=sdf,stereo=chiral,edit=EDIT,alignment=align,
        consensus=hits,rays_seed=29,polar=[dict(site=k,distance=float(np.linalg.norm(a-b))) for a,b,k in polar])
    for key,value in {"geometry":data,"provenance":source}.items():
        (OUT/(key+".json")).write_text(json.dumps(value,default=lambda a:a.round(5).tolist(),separators=(",",":")),encoding="utf8")
    print("Validated all coordinates",align,"ring",ring, "edit extent",a.min(0),a.max(0),flush=True)


if __name__=="__main__":
    prepare()
