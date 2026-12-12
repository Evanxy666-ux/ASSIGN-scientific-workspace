"""Run existing PLIP locally, preserving the historical graph-binding mechanism.

No installation, no remote shell, no network. Input is prepared by trusted code.
"""
import argparse
import os
import hashlib
import importlib.metadata
import json
import logging
from pathlib import Path
import socket
import tempfile

def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def heavy_template(template, sdf_text, expected_smiles, ob, chem):
    """Represent ordinary explicit hydrogens as counts on the same heavy-atom graph."""
    atoms = list(ob.OBMolAtomIter(template))
    hydrogen = [atom for atom in atoms if atom.GetAtomicNum() == 1]
    if not hydrogen:
        return template
    for atom in hydrogen:
        neighbors = list(ob.OBAtomAtomIter(atom))
        if (atom.GetIsotope() or atom.GetFormalCharge() or atom.GetSpinMultiplicity()
                or len(neighbors) != 1 or neighbors[0].GetAtomicNum() <= 1
                or atom.GetBond(neighbors[0]).GetBondOrder() != 1):
            raise ValueError('PLIP_NONORDINARY_EXPLICIT_HYDROGEN')
    rd = chem.MolFromMolBlock(sdf_text, sanitize=True, removeHs=False, strictParsing=True)
    expected = chem.MolFromSmiles(expected_smiles)
    if rd is None or expected is None or rd.GetNumAtoms() != len(atoms):
        raise ValueError('PLIP_AUTHORITY_IDENTITY_OR_STEREOCHEMISTRY_DRIFT')
    if any(a.GetAtomicNum() == 1 and (a.GetAtomMapNum() or a.GetIsotope() or a.GetNumRadicalElectrons()
               or a.GetFormalCharge()) for a in rd.GetAtoms()):
        raise ValueError('PLIP_NONORDINARY_EXPLICIT_HYDROGEN')
    if (chem.MolToSmiles(chem.RemoveHs(rd), isomericSmiles=True)
            != chem.MolToSmiles(expected, isomericSmiles=True)):
        raise ValueError('PLIP_AUTHORITY_IDENTITY_OR_STEREOCHEMISTRY_DRIFT')
    def heavy_signature(mol):
        heavy = [a for a in ob.OBMolAtomIter(mol) if a.GetAtomicNum() != 1]
        indices = {a.GetIdx(): i for i, a in enumerate(heavy)}
        rows = [(a.GetAtomicNum(), a.GetIsotope(), a.GetFormalCharge(), a.IsAromatic(),
                 a.GetX(), a.GetY(), a.GetZ(),
                 a.GetImplicitHCount() + sum(n.GetAtomicNum() == 1 for n in ob.OBAtomAtomIter(a))) for a in heavy]
        bonds = sorted((min(indices[b.GetBeginAtomIdx()], indices[b.GetEndAtomIdx()]),
                        max(indices[b.GetBeginAtomIdx()], indices[b.GetEndAtomIdx()]),
                        b.GetBondOrder(), b.IsAromatic())
                       for b in ob.OBMolBondIter(mol)
                       if b.GetBeginAtomIdx() in indices and b.GetEndAtomIdx() in indices)
        return rows, bonds
    before = heavy_signature(template)
    result = ob.OBMol(template)
    if (not result.DeleteHydrogens() or result.NumAtoms() != len(atoms) - len(hydrogen)
            or heavy_signature(result) != before):
        raise ValueError('PLIP_HEAVY_GRAPH_OR_HYDROGEN_COUNT_DRIFT')
    return result

def graph_signature(mol, indices, ob):
    """Project Open Babel's observed heavy-atom graph onto the supplied atom order."""
    atoms = []
    for idx in indices:
        atom = mol.GetAtom(idx)
        atoms.append([atom.GetAtomicNum(), atom.GetFormalCharge(), atom.IsAromatic()])
    slots = {idx: n for n, idx in enumerate(indices)}
    bonds = []
    for bond in ob.OBMolBondIter(mol):
        i, j = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if i in slots and j in slots:
            ends = sorted([slots[i], slots[j]])
            bonds.append(ends + [bond.GetBondOrder(), bond.IsAromatic()])
    return [atoms, sorted(bonds)]


def run(input_path, *, input_only=False):
    input_path=Path(input_path).resolve();root=input_path.parent
    if not root.is_relative_to(Path(os.environ['ASSIGN_INSTANCE_DATA_ROOT']).resolve()):raise ValueError('PLIP_OUTPUT_OUTSIDE_PLATFORM')
    request=json.loads(input_path.read_text())
    if request.get('scope') not in {'NEW_LOCAL_PLIP_ON_FROZEN_SELECTED_POSE','NEW_LOCAL_PLIP_ON_NEW_D2_SELECTED_POSE','CPU_USER_SUPPLIED_POSE'}:raise ValueError('PLIP_SCOPE_NOT_REGISTERED')
    if importlib.metadata.version('plip')!=request['expected_plip_version']:raise ValueError('PLIP_VERSION_MISMATCH')
    def blocked(*args,**kwargs):raise RuntimeError('LOCAL_PLIP_NETWORK_DISABLED')
    socket.socket.connect=blocked;socket.socket.connect_ex=blocked;socket.create_connection=blocked
    pdb=root/request['pdb_filename'];sdf=root/request['sdf_filename']
    if pdb.parent!=root or sdf.parent!=root or sha(pdb)!=request['input_sha256'] or sha(sdf)!=request['sdf_sha256']:raise ValueError('PLIP_INPUT_BINDING_MISMATCH')
    from lxml import etree
    from plip.basic import config
    from plip.structure.preparation import PDBComplex
    import plip.structure.preparation as prep
    from plip.exchange.report import StructureReport
    from openbabel import openbabel as ob,pybel
    from rdkit import Chem
    logging.disable(logging.CRITICAL);config.NOFIXFILE=True
    original=prep.read_pdb
    captured_graphs=[]
    def read_graph_bound(text,as_string=False):
        molecule,fmt=original(text,as_string=as_string);mol=molecule.OBMol
        sdf_text=sdf.read_text()
        template=heavy_template(pybel.readstring('sdf',sdf_text).OBMol,sdf_text,request['expected_smiles'],ob,Chem)
        pose_atoms=[a for a in ob.OBMolAtomIter(mol) if a.GetResidue().GetName().strip()=='LIG' and a.GetResidue().GetChain()=='B' and a.GetAtomicNum()!=1]
        names={a.GetResidue().GetAtomID(a).strip():a.GetIdx() for a in pose_atoms}
        if len(names)!=len(pose_atoms) or len(names)!=len(request['atom_names']):raise ValueError('PLIP_LIGAND_NAME_GRAPH_MISMATCH')
        if set(names)!=set(request['atom_names']) or len(names)!=template.NumAtoms():raise ValueError('PLIP_LIGAND_NAME_GRAPH_MISMATCH')
        ids={i+1:names[name] for i,name in enumerate(request['atom_names'])};ligand=set(ids.values())
        before=[(a.GetIdx(),a.GetX(),a.GetY(),a.GetZ()) for a in ob.OBMolAtomIter(mol)]
        for bond in [b for b in ob.OBMolBondIter(mol) if b.GetBeginAtomIdx() in ligand or b.GetEndAtomIdx() in ligand]:mol.DeleteBond(bond)
        for b in ob.OBMolBondIter(template):
            a,z=ids[b.GetBeginAtomIdx()],ids[b.GetEndAtomIdx()];mol.AddBond(a,z,b.GetBondOrder());mol.GetBond(a,z).SetAromatic(b.IsAromatic())
        for a in ob.OBMolAtomIter(template):
            dst=mol.GetAtom(ids[a.GetIdx()])
            if dst.GetAtomicNum()!=a.GetAtomicNum():raise ValueError('PLIP_ATOM_ELEMENT_MISMATCH')
            dst.SetFormalCharge(a.GetFormalCharge());dst.SetAromatic(a.IsAromatic());dst.SetHyb(a.GetHyb());dst.SetImplicitHCount(a.GetImplicitHCount());dst.SetSpinMultiplicity(a.GetSpinMultiplicity())
        mol.SetChainsPerceived(True)
        if before!=[(a.GetIdx(),a.GetX(),a.GetY(),a.GetZ()) for a in ob.OBMolAtomIter(mol)]:raise ValueError('PLIP_GRAPH_BINDING_CHANGED_COORDINATES')
        if not all(mol.GetAtom(i).GetResidue().GetChain()=='B' and mol.GetAtom(i).GetResidue().GetName().strip()=='LIG' for i in ligand):raise ValueError('PLIP_RESIDUE_BINDING_CHANGED')
        if input_only or request.get("strict_native_graph_read"):
            observed = graph_signature(mol, list(ids.values()), ob)
            authority = graph_signature(template, list(ids), ob)
            if observed != authority:
                raise ValueError('PLIP_OPENBABEL_GRAPH_BINDING_MISMATCH')
            captured_graphs.append({
                'heavy_atom_count':len(observed[0]), 'graph_sha256':hashlib.sha256(
                    json.dumps(observed,separators=(',', ':')).encode()).hexdigest(),
                'mapping_sha256':hashlib.sha256(
                    json.dumps(list(zip(request['atom_names'], ids.values())),separators=(',', ':')).encode()).hexdigest()})
        return molecule,fmt
    prep.read_pdb=read_graph_bound
    try:
        with tempfile.TemporaryDirectory(prefix='plip_cpu_',dir=root) as scratch:
            obj=PDBComplex();obj.output_path=scratch;obj.load_pdb(pdb.read_text(),as_string=True)
            if (input_only or request.get("strict_native_graph_read")) and len(captured_graphs) != 1:
                raise ValueError('PLIP_OPENBABEL_GRAPH_CAPTURE_COUNT')
            if input_only:
                selected = [ligand for ligand in obj.ligands
                            if (ligand.hetid, ligand.chain, str(ligand.position)) == ('LIG', 'B', '1')]
                if len(selected) != 1:
                    raise ValueError('PLIP_LIGAND_SITE_AMBIGUOUS')
                return {'selected_ligand': 'LIG:B:1', **captured_graphs[0], 'graph_capture_count': 1,
                        'analyzed_pdb_sha256': sha(pdb), 'sdf_sha256': sha(sdf),
                        'graph_binding_worker_sha256': sha(__file__), 'interactions_evaluated': False}
            obj.analyze();report=StructureReport(obj)
            xml=etree.tostring(report.xmlreport,pretty_print=True,encoding='utf8')
    finally:prep.read_pdb=original
    sites=[s for s in etree.fromstring(xml).findall('.//bindingsite') if s.findtext('identifiers/hetid')=='LIG' and s.findtext('identifiers/chain')=='B']
    if len(sites)!=1:raise ValueError('PLIP_LIGAND_SITE_AMBIGUOUS')
    observed=Chem.MolFromSmiles(sites[0].findtext('identifiers/smiles'));expected=Chem.MolFromSmiles(request['expected_smiles'])
    if observed is None or expected is None:raise ValueError('PLIP_GRAPH_INVALID')
    Chem.RemoveStereochemistry(observed);Chem.RemoveStereochemistry(expected)
    graph_ok=Chem.MolToSmiles(observed)==Chem.MolToSmiles(expected)
    xml_file=root/'report.xml'
    with xml_file.open('xb') as f:f.write(xml)
    receipt={'mode':request['scope'],'tool_version':importlib.metadata.version('plip'),'openbabel_version':ob.OBReleaseVersion(),'rdkit_version':importlib.metadata.version('rdkit'),'input_sha256':sha(pdb),'input_request_sha256':sha(input_path),'sdf_sha256':sha(sdf),'xml_sha256':sha(xml_file),'selected_coordinate_sha256':request['selected_coordinate_sha256'],'exit_code':0,'graph_binding':'FROZEN_SDF','graph_validation':'PASS' if graph_ok else 'MISMATCH','coordinate_adapter_change':False,'network_disabled':True,'new_d2_prediction':False,'stereo_recomputed':False,'scientific_eligibility':'CONTACT_REGRESSION_WITH_HISTORICAL_QC' if graph_ok else 'HOLD_GRAPH_MISMATCH'}
    if captured_graphs:
        receipt['graph_read'] = captured_graphs[0]
    if request['scope']=='NEW_LOCAL_PLIP_ON_NEW_D2_SELECTED_POSE':
        receipt.update(coordinate_provenance='NEW_D2_SELECTED_POSE_PARENT_QC',scientific_eligibility='CONTACTS_NEW_D2_SELECTED_POSE' if graph_ok else 'HOLD_GRAPH_MISMATCH',new_d2_prediction=False,historical_fallback=False)
    if request['scope']=='CPU_USER_SUPPLIED_POSE':
        receipt.update(coordinate_provenance='LOCAL_USER_SUPPLIED_SINGLE_POSE', scientific_eligibility='SELECTED_LOCAL_CONTACTS' if graph_ok else 'HOLD_GRAPH_MISMATCH')
    with (root/'receipt.json').open('x') as f:json.dump(receipt,f,indent=2)
    print(json.dumps(receipt))
    if not graph_ok:raise ValueError('PLIP_GRAPH_MISMATCH_CONTACTS_NOT_ELIGIBLE')

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--input',required=True);run(parser.parse_args().input)
