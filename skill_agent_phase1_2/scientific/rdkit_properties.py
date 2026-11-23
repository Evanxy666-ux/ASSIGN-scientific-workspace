"""Explicit local descriptor/identity runner; invoke via existing RDKit launcher.

No salt stripping, neutralization, tautomer normalization or stereoisomer enumeration.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
from pathlib import Path

IMPLEMENTATION = 'ASSIGN_RDKIT_IDENTITY_PROPERTIES_V1'


def identity(smiles, expected_inchikey=None):
    from rdkit import Chem
    if not isinstance(smiles, str) or not smiles or len(smiles)>10000:
        raise ValueError('SMILES_REQUIRED_OR_TOO_LONG')
    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None or not molecule.GetNumAtoms(): raise ValueError('INVALID_SMILES')
    canonical = Chem.MolToSmiles(molecule, canonical=True, isomericSmiles=True)
    key = Chem.MolToInchiKey(molecule)
    if not key: raise ValueError('INCHIKEY_UNAVAILABLE')
    if expected_inchikey and expected_inchikey != key: raise ValueError('IDENTITY_MISMATCH')
    stereo = Chem.FindPotentialStereo(molecule)
    undefined = [{'center':int(item.centeredOn), 'type':str(item.type)} for item in stereo if str(item.specified) == 'Unspecified']
    version = importlib.metadata.version('rdkit')
    identity_hash = hashlib.sha256((IMPLEMENTATION+'\0'+version+'\0'+canonical).encode()).hexdigest()
    return molecule, {'original_smiles':smiles,'canonical_isomeric_smiles':canonical,'full_inchikey':key,
        'identity_hash':identity_hash,'identity_implementation':IMPLEMENTATION,'rdkit_version':version,
        'parse_status':'VALID','stereo_status':'UNDEFINED_STEREO' if undefined else 'AS_REPRESENTED',
        'unspecified_stereo':undefined,'fragment_count':len(Chem.GetMolFrags(molecule)),
        'normalization':'NONE_CANONICAL_SERIALIZATION_ONLY','experimental_identity':'NOT_ESTABLISHED'}


def calculate(record):
    from rdkit import Chem
    from rdkit.Chem import Descriptors, Lipinski, Crippen, QED, rdMolDescriptors, rdDepictor
    from rdkit.Chem.Draw import rdMolDraw2D
    molecule, ident = identity(record['smiles'], record.get('expected_inchikey'))
    values = {'MW':Descriptors.MolWt(molecule),'ExactMW':Descriptors.ExactMolWt(molecule),
        'cLogP':Crippen.MolLogP(molecule),'TPSA':rdMolDescriptors.CalcTPSA(molecule),
        'HBD':Lipinski.NumHDonors(molecule),'HBA':Lipinski.NumHAcceptors(molecule),
        'RotatableBonds':Lipinski.NumRotatableBonds(molecule),'QED':QED.qed(molecule),
        'FormalCharge':Chem.GetFormalCharge(molecule),'HeavyAtomCount':molecule.GetNumHeavyAtoms()}
    drawing = Chem.Mol(molecule); rdDepictor.Compute2DCoords(drawing)
    drawer=rdMolDraw2D.MolDraw2DSVG(600,420);drawer.DrawMolecule(drawing);drawer.FinishDrawing()
    return {'id':record['id'],'identity':ident,'descriptors':values,'svg':drawer.GetDrawingText(),
        'scientific_status':'DESCRIPTORS_NOT_SAFETY_OR_POTENCY','applicability':'NOT_ESTABLISHED',
        'large_molecule_warning':values['MW']>1000,'new_affinity_prediction':False}


def process(records):
    if not 1 <= len(records) <= 10000 or len({r['id'] for r in records}) != len(records):
        raise ValueError('INPUT_ID_COUNT_OR_DUPLICATE')
    if importlib.metadata.version('rdkit') != '2026.3.4':
        # RDKit distributions sometimes retain a zero-padded display version.
        if importlib.metadata.version('rdkit') != '2026.03.4': raise ValueError('RDKIT_ENVIRONMENT_VERSION_DRIFT')
    results = []
    for record in records:
        try: results.append(calculate(record))
        except ValueError as exc: results.append({'id':record['id'],'scientific_status':'HOLD','error':str(exc)})
    return {'implementation':IMPLEMENTATION,'created_utc':datetime.now(timezone.utc).isoformat(),'records':results,'new_model_affinity_jobs':0}


def main():
    from ..run_paths import guarded, sha256
    parser=argparse.ArgumentParser();parser.add_argument('--input',required=True);parser.add_argument('--output',required=True);args=parser.parse_args()
    source=guarded(Path(args.input));target=guarded(Path(args.output))
    request=json.loads(source.read_text(encoding='utf8'));result=process(request['records']);result['input_sha256']=sha256(source)
    with target.open('x',encoding='utf8') as f:json.dump(result,f,ensure_ascii=False,indent=2,allow_nan=False)
    print(json.dumps({'count':len(result['records']),'valid':sum('identity' in r for r in result['records']),'output_sha256':sha256(target)}))


if __name__=='__main__':main()
