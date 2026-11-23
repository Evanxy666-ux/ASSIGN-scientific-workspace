"""Endpoint validity is distinct from model accuracy and applicability."""
import csv
import math
from pathlib import Path


def metadata(path):
    with Path(path).open(encoding='utf-8-sig',newline='') as f:rows=list(csv.DictReader(f))
    if len(rows)!=41 or len({r['id'] for r in rows})!=41:raise ValueError('ENDPOINT_METADATA_INVALID')
    return {row['id']:row for row in rows}


def qualify(predictions, endpoints):
    if set(predictions)!=set(endpoints):raise ValueError('ENDPOINT_SET_MISMATCH')
    result={}
    for key, value in predictions.items():
        row=endpoints[key];numeric=float(value)
        finite=math.isfinite(numeric)
        valid=finite and float(row['minimum'])<=numeric<=float(row['maximum'])
        result[key]={'endpoint_id':key,'raw_value':numeric if finite else str(numeric),'status':'RANGE_VALID' if valid else 'INVALID_OUTPUT_RANGE' if finite else 'NONFINITE_OUTPUT',
            'units':row['units'],'task_type':row['task_type'],'minimum':row['minimum'],'maximum':row['maximum'],
            'applicability':'NOT_ESTABLISHED','experimental_measurement':False,'source_url':row['url']}
    return result


def paired_delta(parent, derivative):
    if not parent.get('endpoint_id') or parent.get('endpoint_id')!=derivative.get('endpoint_id') or parent['units']!=derivative['units'] or parent['task_type']!=derivative['task_type']:
        return {'status':'NOT_COMPARABLE','delta':None}
    if parent['status']!='RANGE_VALID' or derivative['status']!='RANGE_VALID':
        return {'status':'INVALID_PAIRED_ENDPOINT','delta':None}
    return {'status':'DESCRIPTIVE_MODEL_DELTA','delta':derivative['raw_value']-parent['raw_value'],
        'units':parent['units'],'experimental_benefit':'NOT_ESTABLISHED'}
