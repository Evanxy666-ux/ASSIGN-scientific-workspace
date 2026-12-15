"""D2 unified affinity remap. No RNG, model, coordinate or scalar changes."""
from dataclasses import dataclass
from collections import defaultdict
import numpy as np

class RemapQCError(BaseException):
    """Escape Boltz Dataset Exception -> record-zero fallback."""
class RemappedFeatures(dict):
    """In-memory provenance tag; not a model input tensor."""
def require(ok, reason):
    if not ok: raise RemapQCError(reason)

ARITIES = {'rdkit_bounds_index':2,'chiral_atom_index':4,'stereo_bond_index':4,
'planar_bond_index':6,'connected_atom_index':2,'planar_ring_5_index':5,'planar_ring_6_index':6}

@dataclass(frozen=True)
class Crosswalk:
    source: tuple
    target: tuple
    mapping: dict
    statuses: tuple

def build_crosswalk(source,target):
    source,target=tuple(source),tuple(target)
    ss,tt=defaultdict(list),defaultdict(list)
    for i,k in enumerate(source):
        if k is not None: ss[k].append(i)
    for i,k in enumerate(target):
        require(k is not None,'UNRESOLVED_TARGET_IDENTITY')
        tt[k].append(i)
    mapping,statuses={},[]
    for i,k in enumerate(source):
        if k is None: status='UNRESOLVED'
        elif len(ss[k])!=1 or len(tt[k])>1: status='AMBIGUOUS'
        elif not tt[k]: status='DROPPED'
        else: status='ONE_TO_ONE'; mapping[i]=tt[k][0]
        statuses.append(status)
    require(all(len(tt[k])==1 and len(ss[k])==1 for k in tt if tt[k]),
            'AMBIGUOUS_OR_UNRESOLVED_TARGET_IDENTITY')
    require(len(mapping)==len(target),'TARGET_BIJECTION_FAILED')
    return Crosswalk(source,target,mapping,tuple(statuses))

def as_numpy(value):
    if isinstance(value,np.ndarray): return value
    require(hasattr(value,'detach') and str(value.device)=='cpu','PRE_BATCH_CPU_TENSOR_REQUIRED')
    return value.detach().numpy()

def like(original,array):
    return array.astype(original.dtype,copy=True) if isinstance(original,np.ndarray) else original.new_tensor(array)

def validate_mapped_identity(old,new,cw):
    require(old.shape==new.shape,'CONSTRAINT_CARDINALITY_CHANGED')
    for oi,ni in zip(old.flat,new.flat):
        require(0<=int(oi)<len(cw.source) and 0<=int(ni)<len(cw.target),'INDEX_OUT_OF_REAL_ATOM_RANGE')
        require(cw.source[int(oi)]==cw.target[int(ni)],'WRONG_BUT_IN_RANGE_ATOM_IDENTITY')

def remap_features(features,cw,*,layout='FULL',enabled=True,compute_affinity=True,chain_asym=None):
    if not enabled or not compute_affinity: return features
    require(layout=='FULL','ALREADY_REMAPPED_OR_UNKNOWN_LAYOUT')
    require(not isinstance(features,RemappedFeatures),'ALREADY_REMAPPED_OR_UNKNOWN_LAYOUT')
    pad=as_numpy(features['atom_pad_mask']); n=len(cw.target)
    require(pad.ndim==1 and len(pad)>=n and np.all(pad[:n]==1) and not np.any(pad[n:]),
            'INVALID_REAL_ATOM_PADDING_LAYOUT')
    result=RemappedFeatures(features)
    for key,arity in ARITIES.items():
        require(key in features,'MISSING_CONSTRAINT_FIELD:'+key)
        arr=as_numpy(features[key])
        require(arr.ndim==2 and arr.shape[0]==arity and arr.dtype.kind in 'iu','INVALID_CONSTRAINT_SHAPE_OR_DTYPE:'+key)
        new=np.empty_like(arr)
        for idx in np.ndindex(arr.shape):
            oi=int(arr[idx])
            require(0<=oi<len(cw.source),'SOURCE_INDEX_OUT_OF_RANGE:'+key)
            require(cw.statuses[oi]=='ONE_TO_ONE','CONSTRAINT_NOT_REPRESENTABLE_AFTER_CROP:'+key+':'+str(oi)+':'+cw.statuses[oi])
            new[idx]=cw.mapping[oi]
        validate_mapped_identity(arr,new,cw)
        result[key]=like(features[key],new)
    # Chain indices are table ordinals; NOT atom indices. Current fixtures have
    # empty connections/symmetric fields. Reject nonidentity label mapping:
    # Connections uses chain matrix indices whereas COM uses asym masks.
    for key in ('connected_chain_index','symmetric_chain_index'):
        require(key in features,'MISSING_CHAIN_CONSTRAINT:'+key)
        a=as_numpy(features[key])
        require(a.ndim==2 and a.shape[0]==2 and a.dtype.kind in 'iu','INVALID_CHAIN_INDEX')
        for ordinal in a.flat:
            require(chain_asym is not None and int(ordinal) in chain_asym,'CHAIN_IDENTITY_UNRESOLVED')
            asym=chain_asym[int(ordinal)]
            require(asym==int(ordinal),'NONCONTIGUOUS_CHAIN_CONSUMER_SEMANTICS_UNRESOLVED')
            require(any(k[2]==asym for k in cw.target),'CHAIN_EMPTY_AFTER_CROP')
            if key=='symmetric_chain_index':
                require(all(cw.statuses[i]=='ONE_TO_ONE' for i,k in enumerate(cw.source)
                            if k is not None and k[2]==asym),'PARTIAL_SYMMETRIC_CHAIN_UNSUPPORTED')
    require(as_numpy(features['connected_atom_index']).shape[1]==as_numpy(features['connected_chain_index']).shape[1],
            'CONNECTION_COLUMN_MISMATCH')
    require(not as_numpy(features.get('contact_pair_index',np.empty((2,0),dtype=int))).size,
            'UNEXPECTED_CONTACT_CONSTRAINT_SCOPE')
    for key in features:
        if key not in ARITIES: require(result[key] is features[key],'NON_INDEX_FEATURE_CHANGED:'+key)
    return result

def assert_bridge(processed,pre):
    for key in ('chains','residues','bonds','mask'):
        require(np.array_equal(getattr(processed,key),getattr(pre,key)),
                'PROCESSED_PREAFFINITY_IDENTITY_BRIDGE_UNRESOLVED:'+key)
    require(np.array_equal(processed.atoms['name'],pre.atoms['name']),
            'PROCESSED_PREAFFINITY_IDENTITY_BRIDGE_UNRESOLVED:atoms')

def identities(structure,molecules,record_id):
    require(bool(record_id),'MISSING_RECORD_ID')
    full=[None]*len(structure.atoms)
    for chain in structure.chains:
        for ri in range(int(chain['res_idx']),int(chain['res_idx']+chain['res_num'])):
            res=structure.residues[ri]; rn=str(res['name'])
            require(rn in molecules,'MISSING_CHEMICAL_GRAPH:'+rn)
            names=defaultdict(list)
            for atom in molecules[rn].GetAtoms():
                require(atom.HasProp('name'),'MISSING_PROCESSED_ATOM_NAME')
                names[atom.GetProp('name')].append(atom)
            for i in range(int(res['atom_idx']),int(res['atom_idx']+res['atom_num'])):
                name=str(structure.atoms[i]['name']); matches=names[name]
                require(len(matches)==1,'AMBIGUOUS_PROCESSED_ATOM_NAME:'+rn+':'+name)
                k=(record_id,str(chain['name']),int(chain['asym_id']),int(chain['entity_id']),
                   int(chain['sym_id']),ri,int(res['res_idx']),rn,name,matches[0].GetAtomicNum())
                require(full[i] is None,'OVERLAPPING_FULL_ATOM_SPANS'); full[i]=k
    require(all(k is not None for k in full),'UNASSIGNED_FULL_ATOM')
    return full

def target_identities(data,features,full):
    pad=as_numpy(features['atom_pad_mask']); n=int(np.count_nonzero(pad))
    require(np.all(pad[:n]==1) and not np.any(pad[n:]),'NONCONTIGUOUS_PADDING')
    names=as_numpy(features['ref_atom_name_chars'])[:n]
    elements=as_numpy(features['ref_element'])[:n]
    ato=as_numpy(features['atom_to_token'])[:n]
    require(names.ndim==3 and names.shape[1:]==(4,64),'UNEXPECTED_ATOM_NAME_ENCODING')
    require(elements.ndim==2 and elements.shape[1]==128,'UNEXPECTED_ELEMENT_ENCODING')
    require(ato.ndim==2 and ato.shape[1]>=len(data.tokens),'UNEXPECTED_ATOM_TO_TOKEN')
    for a in (names,elements,ato):
        require(np.all((a==0)|(a==1)) and np.all(a.sum(axis=-1)==1),'NON_ONE_HOT_IDENTITY_FEATURE')
    keys=defaultdict(list)
    for k in full: keys[(k[2],k[6],k[7],k[8],k[9])].append(k)
    target=[]
    for j in range(n):
        ti=int(ato[j].argmax()); require(ti<len(data.tokens),'TOKEN_INDEX_IS_PADDING')
        t=data.tokens[ti]
        name=''.join(chr(int(v)+32) for v in names[j].argmax(-1)).rstrip()
        z=int(elements[j].argmax())
        found=keys[(int(t['asym_id']),int(t['res_idx']),str(t['res_name']),name,z)]
        require(len(found)==1,'FEATURE_ATOM_IDENTITY_UNRESOLVED')
        k=found[0]
        require(k[3]==int(t['entity_id']) and k[4]==int(t['sym_id']),'TOKEN_ENTITY_MISMATCH')
        target.append(k)
    expected=[full[i] for t in data.tokens for i in range(int(t['atom_idx']),int(t['atom_idx']+t['atom_num']))]
    require(target==expected,'FEATURE_TOKEN_SPAN_IDENTITY_MISMATCH')
    return target

def apply_to_boltz(data,molecules,features,record_id,processed):
    assert_bridge(processed,data.structure)
    full=identities(data.structure,molecules,record_id)
    target=target_identities(data,features,full)
    cw=build_crosswalk(full,target)
    result=remap_features(features,cw,chain_asym={i:int(c['asym_id']) for i,c in enumerate(data.structure.chains)})
    return result,cw
