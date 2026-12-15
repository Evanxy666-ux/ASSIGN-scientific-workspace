"""D2 affinity-featurizer hook and record-zero-fallback guard; CPU pre-model.
Install once per isolated process after frozen source gates, before datamodule
creation. This review package is NOT execution authorized.
"""
import functools,inspect,hashlib
from pathlib import Path
from contextvars import ContextVar
from types import SimpleNamespace
import numpy as np
from affinity_atom_remap import RemapQCError,require,apply_to_boltz
_ACTIVE=ContextVar('d2_record',default=None)

def install_hooks(feature_module,dataset_class,*,record_id,processed_path,expected_smiles):
    require(not getattr(feature_module,'_d2_installed',False),'D2_ALREADY_INSTALLED')
    original=feature_module.Boltz2Featurizer.process
    signature=inspect.signature(original)
    original_getitem=dataset_class.__getitem__
    @functools.wraps(original_getitem)
    def getitem(self,idx):
        if not self.affinity: return original_getitem(self,idx)
        require(_ACTIVE.get() is None,'RECORD_ZERO_FALLBACK_OR_REENTRANCY_BLOCKED')
        require(self.manifest.records[idx].id==record_id,'JOB_RECORD_ID_MISMATCH')
        token=_ACTIVE.set(record_id)
        try:
            return original_getitem(self,idx)
        except RemapQCError: raise
        except Exception as exc:
            raise RemapQCError('AFFINITY_DATASET_FAIL_CLOSED:'+type(exc).__name__+':'+str(exc)) from exc
        finally: _ACTIVE.reset(token)
    @functools.wraps(original)
    def process(*args,**kwargs):
        bound=signature.bind(*args,**kwargs); bound.apply_defaults()
        if not bound.arguments['compute_affinity']: return original(*args,**kwargs)
        require(_ACTIVE.get()==record_id,'MISSING_AFFINITY_RECORD_CONTEXT')
        require(bound.arguments['compute_constraint_features'],'CONSTRAINT_FEATURES_REQUIRED')
        try:
            # Load only identity tables, never object payloads or B cache.
            with np.load(processed_path,allow_pickle=False) as archive:
                processed=SimpleNamespace(**{k:archive[k] for k in ('atoms','chains','residues','bonds','mask')})
            data=bound.arguments['data']; mols=bound.arguments['molecules']
            from rdkit import Chem
            ligand_names=set(str(t['res_name']) for t in data.tokens if t['affinity_mask'])
            require(len(ligand_names)==1,'LIGAND_GRAPH_SCOPE_UNRESOLVED')
            actual=Chem.RemoveHs(mols[next(iter(ligand_names))])
            authority=Chem.MolFromSmiles(expected_smiles)
            require(authority is not None and Chem.MolToSmiles(actual)==Chem.MolToSmiles(authority),'LIGAND_GRAPH_AUTHORITY_MISMATCH')
            features=original(*args,**kwargs)
            features,_=apply_to_boltz(data,mols,features,record_id,processed)
            return features
        except RemapQCError: raise
        except Exception as exc:
            raise RemapQCError('AFFINITY_FEATURIZER_FAIL_CLOSED:'+type(exc).__name__+':'+str(exc)) from exc
    feature_module.Boltz2Featurizer.process=process
    dataset_class.__getitem__=getitem
    feature_module._d2_installed=True

def install_for_job(root,row):
    import boltz.data.feature.featurizerv2 as feature_module
    import boltz.data.module.inferencev2 as inference_module
    # No model calls. Hash gates precede monkeypatching.
    baseline=Path(root)/'01_source_baseline/EXPECTED_PRODUCTION_ASSETS.json'
    import json
    assets=json.loads(baseline.read_text())['assets']
    for module in (feature_module,inference_module):
        p=Path(module.__file__); entries=[a for a in assets if a['path']==str(p)]
        require(len(entries)==1,'SOURCE_GATE_UNREGISTERED')
        require(hashlib.sha256(p.read_bytes()).hexdigest()==entries[0]['sha256'],'SOURCE_GATE_MISMATCH')
    rid=row['input_record_id']
    processed=Path(root)/row['output_dir']/('boltz_results_'+rid)/'processed/structures'/(rid+'.npz')
    install_hooks(feature_module,inference_module.PredictionDataset,record_id=rid,
                  processed_path=processed,expected_smiles=row['frozen_isomeric_smiles'])

