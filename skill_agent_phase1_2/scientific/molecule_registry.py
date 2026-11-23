"""Provenance rows remain separate even when complete chemical identities agree."""
from .rdkit_properties import identity


def register_identities(records):
    molecules={};sources=[];errors=[]
    for row in records:
        try:
            _, identified=identity(row['smiles'],row.get('expected_inchikey'))
            key=identified['identity_hash'];molecules.setdefault(key,identified)
            sources.append({'source_id':row['id'],'identity_hash':key})
        except ValueError as exc:errors.append({'source_id':row['id'],'error':str(exc),'status':'HOLD'})
    return {'molecules':molecules,'source_bindings':sources,'errors':errors,
        'source_count':len(records),'chemical_identity_count':len(molecules),'undefined_stereo_not_enumerated':True}
