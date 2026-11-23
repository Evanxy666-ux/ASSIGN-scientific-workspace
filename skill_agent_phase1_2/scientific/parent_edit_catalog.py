"""Versioned, local B-mode enumeration of individually reviewed C–halogen sites."""
import json
import hashlib
import sys
from pathlib import Path

from .catalog_chemistry import (
    chemical_identity, descriptors, parse_mapped, reconstruct_preserving_attributes,
)
from .contracts import digest, file_hash, is_sha256
from .edit_catalog import catalog_hash, entry_hash
from .edit_validation import EditValidationError


VERSION = 'assign.parent_edit_catalog.v2'
RULE = 'TERMINAL_HALOGEN_TO_EXPLICIT_H_V1'
B = 'RULE_ENUMERATED_MODEL_SELECTED'


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def implementation():
    return {name:file_hash(Path(__file__).with_name(name)) for name in
            ('parent_edit_catalog.py', 'catalog_chemistry.py', 'edit_validation.py')}


def _depiction(mol, highlighted=()):
    from rdkit.Chem.Draw import rdMolDraw2D
    drawer = rdMolDraw2D.MolDraw2DSVG(600, 360)
    indices = [a.GetIdx() for a in mol.GetAtoms() if a.GetAtomMapNum() in highlighted]
    rdMolDraw2D.PrepareAndDrawMolecule(drawer, mol, highlightAtoms=indices)
    drawer.FinishDrawing()
    return drawer.GetDrawingText()


def preview(source):
    """Deterministic atom numbering for the registered, unmodified stereochemical graph."""
    from rdkit import Chem, rdBase
    _require(all(source.get(k) for k in ('research_id', 'parent_id', 'source_run_id', 'source_record_id'))
             and all(is_sha256(source.get(k)) for k in ('registry_identity_hash', 'input_sha256')),
             'REGISTERED_PARENT_SOURCE_REQUIRED')
    smiles = source['canonical_isomeric_smiles']
    _require(isinstance(smiles, str) and 0 < len(smiles) <= 10000, 'PARENT_SMILES_REQUIRED')
    mol = Chem.MolFromSmiles(smiles)
    _require(mol is not None and 0 < mol.GetNumAtoms() <= 512
             and len(Chem.GetMolFrags(mol)) == 1 and all(a.GetAtomMapNum() == 0 for a in mol.GetAtoms()),
             'SINGLE_REGISTERED_UNMAPPED_PARENT_GRAPH_REQUIRED')
    canon = Chem.MolToSmiles(mol, isomericSmiles=True)
    mol = Chem.MolFromSmiles(canon)
    identity = chemical_identity(mol)
    _require(identity['full_inchikey'] == source.get('full_inchikey') and
             not any(str(x.specified) != 'Specified' for x in Chem.FindPotentialStereo(mol)),
             'PARENT_IDENTITY_OR_UNRESOLVED_STEREO')
    for i, atom in enumerate(mol.GetAtoms(), 1):
        atom.SetAtomMapNum(i)
    mapped = Chem.MolToSmiles(mol, isomericSmiles=True, allHsExplicit=True)
    indexed = parse_mapped(mapped)
    same = chemical_identity(indexed)
    _require(all(identity[k] == same[k] for k in ('identity_hash', 'full_inchikey', 'formula', 'graph_sha256')),
             'MAPPED_PARENT_IDENTITY_CHANGED')
    sites = []
    for atom in indexed.GetAtoms():
        if atom.GetAtomicNum() not in (9, 17, 35, 53) or atom.GetDegree() != 1 or atom.IsInRing():
            continue
        carbon = atom.GetNeighbors()[0]
        bond = indexed.GetBondBetweenAtoms(atom.GetIdx(), carbon.GetIdx())
        if (carbon.GetAtomicNum() != 6 or carbon.GetFormalCharge() or atom.GetFormalCharge()
                or atom.GetIsotope() or bond.GetBondType() != Chem.BondType.SINGLE):
            continue
        sites.append({'editable_map':atom.GetAtomMapNum(), 'anchor_map':carbon.GetAtomMapNum(), 'rule':RULE})
    sites.sort(key=lambda s:s['editable_map'])
    payload = {'source':source, 'mapped_smiles':mapped, 'mapping_method':'CANONICAL_ISOMERIC_ORDER_V1',
               'parent_identity_hash':identity['identity_hash'], 'atom_maps':list(range(1, mol.GetNumAtoms()+1)),
               'possible_sites':sites, 'rdkit_version':rdBase.rdkitVersion, 'implementation':implementation()}
    return {**payload, 'review_sha256':digest(payload), 'structure_svg':_depiction(indexed)}


def _reconstruct(mapped, site):
    source = parse_mapped(mapped)
    atoms = {a.GetAtomMapNum():a for a in source.GetAtoms()}
    leaving, anchor = site['editable_map'], site['anchor_map']
    count = atoms[anchor].GetNumExplicitHs() + 1
    ops = [['DEL_ATOM', leaving], ['STOP']]
    result = reconstruct_preserving_attributes(mapped, ops, [{'map_id':anchor,'count':count}])
    result.pop('sdf_block')
    # The chemistry adapter also computes a historical 008 benchmark. Never
    # use or publish that reference as a prospective parent's objective.
    obj = {'objective':'LOWER_MW', 'delta_MW':result['descriptors']['delta_MW'],
           'mw_reduction_da':result['descriptors']['mw_reduction_da']}
    result.update(objective=obj, objective_evaluation=obj, goal_status='DIRECTIONAL_ONLY'
                  if obj['mw_reduction_da'] > 0 else 'NOT_MET')
    return result, [{'op':'DEL_ATOM','map_id':leaving},
                    {'op':'SET_EXPLICIT_HS','map_id':anchor,'count':count}, {'op':'STOP'}]


def build(source, review, known_keys):
    p = preview(source)
    _require(review.get('review_sha256') == p['review_sha256'] and review.get('rule') == RULE,
             'PARENT_REVIEW_SCOPE_CHANGED')
    selected = review['editable_maps']
    protected = review['protected_maps']
    _require(isinstance(selected, list) and 0 < len(selected) <= 16 and all(type(i) is int for i in selected)
             and isinstance(protected, list) and all(type(i) is int for i in protected)
             and len(set(selected)) == len(selected) and len(set(protected)) == len(protected),
             'EXPLICIT_UNIQUE_REVIEWED_MAPS_REQUIRED')
    sites = [s for s in p['possible_sites'] if s['editable_map'] in selected]
    edited = {s[k] for s in sites for k in ('editable_map','anchor_map')}
    _require(len(sites) == len(selected) and set(protected) == set(p['atom_maps']) - edited,
             'PROTECTED_SCOPE_OR_REVIEWED_SITE_MISMATCH')
    _require(isinstance(known_keys, list) and all(is_sha256(k) for k in known_keys)
             and digest(source['full_inchikey']) in known_keys, 'REGISTERED_NOVELTY_INDEX_REQUIRED')
    regions = {str(s['editable_map']):{'anchor_map':s['anchor_map'], 'editable_maps':[s['editable_map']]} for s in sites}
    binding = {k:source[k] for k in ('research_id','parent_id','source_record_id','source_run_id','input_sha256',
                                     'full_inchikey','registry_identity_hash')}
    binding.update(parent_identity_hash=p['parent_identity_hash'], mapped_smiles_sha256=digest(p['mapped_smiles']),
                   protected_maps=sorted(protected), regions=regions, reviewed_scope_sha256=p['review_sha256'],
                   rule=RULE, editing_region_review='EXPLICIT_USER_SELECTION_OF_REGISTERED_MAPPING')
    source_hash = digest(binding)
    mol = parse_mapped(p['mapped_smiles'])
    parent = {'identity':chemical_identity(mol), 'descriptors':descriptors(mol), 'artifacts':{}}
    seen = set(known_keys)
    entries, attempts = [], []
    svgs = {'parent':_depiction(mol, edited)}
    parent['artifacts']['svg_sha256'] = hashlib.sha256(svgs['parent'].encode('utf8')).hexdigest()
    for site in sites:
        try:
            result, typed = _reconstruct(p['mapped_smiles'], site)
        except EditValidationError as exc:
            attempts.append({**site,'status':'HOLD','reason':exc.code})
            continue
        key = digest(result['identity']['full_inchikey'])
        if key in seen:
            attempts.append({**site,'status':'DUPLICATE_IDENTITY'})
            continue
        seen.add(key)
        eid = 'EDIT-' + digest([source_hash, site, key])[:20]
        entry = {'catalog_entry_id':eid,'source_binding_sha256':source_hash,'rule_id':RULE,
                 'family_id':'DEHALOGENATION_TO_H','rule_label':RULE,'edited_maps':[site['editable_map']],
                 'anchor_map':site['anchor_map'], 'typed_operations':typed,'chemical_status':'QUALIFIED',
                 'goal_status':result['goal_status'],'novelty_status':'NOT_IN_BOUND_INDEX','validation':result,
                 'identity':result['identity'],'descriptors':result['descriptors'],'objective':result['objective'],
                 'artifacts':{}}
        svgs[eid] = _depiction(parse_mapped(result['identity']['mapped_smiles']), [site['anchor_map']])
        entry['artifacts']['svg_sha256'] = hashlib.sha256(svgs[eid].encode('utf8')).hexdigest()
        entry['entry_sha256'] = entry_hash(entry)
        entries.append(entry)
        attempts.append({**site,'status':'QUALIFIED','catalog_entry_id':eid})
    catalog = {'schema_version':VERSION,'mode':B,'catalog_id':'CAT-'+source_hash[:24],'source_binding':binding,
               'source_binding_sha256':source_hash,'source':source,'review':{**review,'editable_maps':sorted(selected),
               'protected_maps':sorted(protected)},'mapped_smiles':p['mapped_smiles'],'known_index_binding':{
                   'keys_sha256':digest(sorted(set(known_keys))), 'scope':'REGISTERED_INPUTS_AND_DERIVATIVES'},
               'code_manifest':p['implementation'],'rdkit_version':p['rdkit_version'],'parent':parent,'entries':entries,
               'raw_enumeration':attempts,'counts':{'raw_enumerated':len(sites),'eligible':len(entries)},
               'new_model_generation':False,'new_affinity_prediction':False}
    catalog['catalog_sha256'] = catalog_hash(catalog)
    return {'catalog':catalog, 'structures':svgs}


def validate_choice(catalog, selection):
    _require(catalog.get('schema_version') == VERSION and catalog.get('catalog_sha256') == catalog_hash(catalog)
             and catalog.get('code_manifest') == implementation(), 'GENERIC_CATALOG_HASH_OR_VERSION_DRIFT')
    p = preview(catalog['source'])
    _require(p['mapped_smiles'] == catalog['mapped_smiles'] and p['review_sha256'] == catalog['review']['review_sha256']
             and catalog['source_binding_sha256'] == digest(catalog['source_binding']), 'CATALOG_PARENT_DRIFT')
    entry = next((e for e in catalog['entries'] if e['catalog_entry_id'] == selection.get('catalog_entry_id')
                  and e['entry_sha256'] == entry_hash(e) == selection.get('entry_sha256')), None)
    _require(entry is not None and entry['source_binding_sha256'] == catalog['source_binding_sha256'],
             'QUALIFIED_CATALOG_CHOICE_REQUIRED')
    site = next((s for s in p['possible_sites'] if [s['editable_map']] == entry['edited_maps']
                 and s['anchor_map'] == entry['anchor_map'] and s['editable_map'] in catalog['review']['editable_maps']
                 and not {s['editable_map'],s['anchor_map']}.intersection(catalog['review']['protected_maps'])), None)
    _require(site is not None, 'CATALOG_SITE_OUTSIDE_REVIEW')
    result, typed = _reconstruct(p['mapped_smiles'], site)
    _require(result == entry['validation'] and typed == entry['typed_operations'] and result['identity'] == entry['identity'],
             'RECONSTRUCTED_REGISTERED_CHEMISTRY_MISMATCH')
    return {**result,'catalog_entry_id':entry['catalog_entry_id'],'entry_sha256':entry['entry_sha256'],
            'source_binding_sha256':catalog['source_binding_sha256'],'source_binding':catalog['source_binding']}


def main():
    try:
        wire = sys.stdin.buffer.read(4_000_001)
        _require(len(wire) <= 4_000_000, 'PARENT_CATALOG_REQUEST_TOO_LARGE')
        request = json.loads(wire)
        if request['action'] == 'PREVIEW':
            result = preview(request['source'])
        elif request['action'] == 'BUILD':
            result = build(request['source'], request['review'], request['known_keys'])
        else:
            raise ValueError('UNKNOWN_PARENT_CATALOG_ACTION')
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        return 0
    except (ValueError, KeyError, TypeError, ImportError, EditValidationError) as exc:
        code = getattr(exc, 'code', str(exc))
        print(json.dumps({'error':code if code.isupper() and code.replace('_','').isalnum() else 'PARENT_CATALOG_INVALID'}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
