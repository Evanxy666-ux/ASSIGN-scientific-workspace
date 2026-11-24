"""Contact overlap is restricted to verified common coverage and identity."""
import pytest

from skill_agent_phase1_2.backend.cpu_pose_evidence import compare_evidence


def analysis(ident,coverage,positions):
    return dict(id=ident,version_id='v',accession='receptor',sequence_sha256='seq',
                construct='region',source_type='test',label=ident,contact_protocol='method',
                comparable_region='canonical',coverage=coverage,contact_status='QUALIFIED',
                contacts=[{'canonical_position':c,'interaction_type':'hydrogen_bond'} for c in positions])


def test_common_coverage_direction_and_exclusions():
    ref=analysis('r',[1,2,3,4,5],[1,2,3])
    can=analysis('c',[2,3,4,6],[3,4,6])
    value=compare_evidence(ref,can)
    assert value['common_coverage']==[2,3,4]
    assert value['shared']==[3] and value['reference_only']==[2] and value['candidate_only']==[4]
    assert value['j_res']==pytest.approx(1/3)
    assert value['intersection_size']==1 and value['union_size']==3
    assert value['excluded']=={'not_observed_in_candidate':[1,5],'not_observed_in_reference':[6]}
    assert value['contact_types']==[['hydrogen_bond'],['hydrogen_bond']]


def test_no_contacts_or_missing_coverage():
    ref=analysis('a',[1,2],[])
    can=analysis('b',[1,3],[3])
    assert compare_evidence(ref,can)['j_res'] is None
    with pytest.raises(ValueError, match='NO_COMMON'):
        compare_evidence(ref,analysis('b',[3],[3]))


@pytest.mark.parametrize('field,value', [('sequence_sha256','mismatch'),('comparable_region','different'),
    ('contact_protocol','uncertain'),('contact_status','NOT_QUALIFIED'),('version_id','another'),('accession','other')])
def test_incomparable_pairs_do_not_publish_a_value(field,value):
    left=analysis('a',[1],[1])
    right=analysis('b',[1],[1])
    right[field]=value
    with pytest.raises(ValueError):
        compare_evidence(left,right)
