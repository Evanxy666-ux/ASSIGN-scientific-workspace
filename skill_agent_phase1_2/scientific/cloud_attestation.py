"""Explicitly invoked read-only probe of the approved host. No credential discovery."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from .operator_ssh import ssh_client_args
from .cloud_deployment import DEPLOYMENT

PROJECT = Path(__file__).resolve().parents[2]
HOST = DEPLOYMENT.host_alias
PYTHON = DEPLOYMENT.python
JOB_ROOT = DEPLOYMENT.job_root
MANIFEST = PROJECT / DEPLOYMENT.source_assets_manifest


def _ownership_program():
    return '''
def observe_ownership(root, history, data_mount, partition, processes):
 info={'readable':os.access(root,os.R_OK),'searchable':os.access(root,os.X_OK),
       'symlink_free':all(not p.is_symlink() for p in [root,*root.parents]),
       'lease_exists':(root/'.assign-gpu-lease.json').exists() or (root/'.assign-gpu-lease.json').is_symlink(),
       'registration_exists':(root/'_control/registration.json').exists()}
 try:
  info.update(device=root.stat().st_dev,data_device=data_mount.stat().st_dev,rawdev=partition.stat().st_rdev)
  info['same_data_filesystem']=info['device']==info['data_device']==info['rawdev']
 except OSError:info['same_data_filesystem']=False
 info['lease_absence_verified']=root.is_dir() and info['symlink_free'] and not info['lease_exists']
 try:lines=Path('/proc/locks').read_text().splitlines();locks_readable=True
 except OSError:lines=[];locks_readable=False
 locks=[]
 for name in ('driver.lock','gpu0.lock','gpu1.lock'):
  path=history/'08_runtime'/name
  item={'path':str(path),'exists':path.is_file(),'symlink':path.is_symlink(),'holder_pids':[]}
  if item['exists'] and not item['symlink'] and locks_readable:
   try:
    st=path.stat();identity=(os.major(st.st_dev),os.minor(st.st_dev),st.st_ino)
    for line in lines:
     parts=line.split()
     for i,part in enumerate(parts):
      fields=part.split(':')
      if len(fields)!=3:continue
      try:
       if (int(fields[0],16),int(fields[1],16),int(fields[2]))==identity and i>0:item['holder_pids'].append(int(parts[i-1]))
      except ValueError:pass
   except OSError:item['read_error']=True
  locks.append(item)
 verified=(root.is_dir() and os.access(root,os.W_OK|os.X_OK) and info['same_data_filesystem']
           and info['lease_absence_verified'] and locks_readable and not processes
           and all(p['exists'] and not p['symlink'] and not p['holder_pids'] and not p.get('read_error') for p in locks))
 return info,{'status':'QUIESCENT_READ_ONLY_VERIFIED' if verified else 'REQUIRES_JOB_OWNERSHIP_RECONCILIATION',
              'historical_root':str(history),'legacy_locks':locks,'proc_locks_readable':locks_readable,
              'other_potential_writers':processes,'assign_lease_absent':info['lease_absence_verified'],
              'executor_ownership_granted':False,'observed_at_unix':time.time()}
'''


def probe_program(job_identity=None, *, staging_files=None):
    import hashlib
    if hashlib.sha256(MANIFEST.read_bytes()).hexdigest() != DEPLOYMENT.source_assets_manifest_sha256:
        raise ValueError('REGISTERED_SOURCE_ASSET_MANIFEST_DRIFT')
    assets = json.loads(MANIFEST.read_text(encoding='utf8'))['assets']
    storage = json.loads(DEPLOYMENT.raw_bytes)['storage']
    program = '''import os,sys,json,hashlib,importlib,importlib.metadata,subprocess,shutil,time
from pathlib import Path
assets = ''' + repr(assets) + '''
report = {'observed_at_unix':time.time(),'python':sys.version,'executable':sys.executable,'modules':{},'assets':[]}
for name in ('boltz','torch','numpy'):
 try:
  module=importlib.import_module(name)
  report['modules'][name]={'import_version':str(getattr(module,'__version__','UNKNOWN')),'metadata_version':importlib.metadata.version(name),'origin':module.__file__}
 except Exception as exc:report['modules'][name]={'error':type(exc).__name__}
for asset in assets:
 try:
  h=hashlib.sha256()
  with open(asset['path'],'rb') as stream:
   for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
  actual=h.hexdigest()
  report['assets'].append({'path':asset['path'],'expected_sha256':asset['sha256'],'actual_sha256':actual,'size':os.stat(asset['path']).st_size,'status':'MATCH' if actual==asset['sha256'] else 'DRIFT'})
 except Exception as exc:report['assets'].append({'path':asset['path'],'status':'UNREADABLE','error':type(exc).__name__})
for key,command in [('gpu',['nvidia-smi','--query-gpu=uuid,name,memory.total,memory.free','--format=csv,noheader']),('gpu_processes',['nvidia-smi','--query-compute-apps=gpu_uuid,pid,process_name,used_memory','--format=csv,noheader'])]:
 try:
  p=subprocess.run(command,capture_output=True,text=True,timeout=20)
  report[key]={'exit_code':p.returncode,'data':p.stdout.strip()}
 except Exception as exc:report[key]={'error':type(exc).__name__}
report['boot_id']=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
report['ram']=dict(line.split(':',1) for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith(('MemTotal:','MemAvailable:')))
root=Path(''' + repr(JOB_ROOT) + ''')
report['job_root']={'path':str(root),'exists':root.is_dir(),'writable':os.access(root,os.W_OK),'parent_writable':os.access(root.parent,os.W_OK),'overlap_policy':'NEW_JOB_ROOT_ONLY'}
report['disk_free_bytes']=shutil.disk_usage(root.parent).free
# Names and PIDs only; never record command arguments, environment or credentials.
processes=[]
for item in Path('/proc').iterdir():
 if not item.name.isdigit() or int(item.name)==os.getpid():continue
 try:
  name=(item/'comm').read_text().strip()
  if any(x in name.lower() for x in ('boltz','python','openclaw')) or name.lower() in ('node','nodejs'):processes.append({'pid':int(item.name),'name':name})
 except OSError:pass
report['potential_writers']=processes
report['single_writer_status']='REQUIRES_JOB_OWNERSHIP_RECONCILIATION'
''' + _ownership_program() + '''
root_info,ownership=observe_ownership(root,Path(''' + repr(DEPLOYMENT.historical_root) + '''),Path(''' + repr(storage['data_mount']) + '''),Path(''' + repr(storage['expected_block_partition']) + '''),processes)
report['job_root'].update(root_info)
report['ownership']=ownership
report['billing_status']='NOT_VERIFIED'
report['calculation_started']=False
print(json.dumps(report,sort_keys=True))
'''
    if job_identity is not None:
        from .cloud_identity import validated_identity
        identity=validated_identity(job_identity)
        # Fixed relative locations derived only from a validated canonical JobID.
        extra='''
identity = '''+repr(identity)+'''
job=root/identity['job_id']/identity['attempt_id']
registration=root/'_control/jobs'/identity['job_id']/'registration.json'
paths=[job,registration,*job.parents,*registration.parents]
safe=all(not p.is_symlink() for p in paths) and job.resolve().is_relative_to(root.resolve())
controls=('request.json','receipt.json','launch_gate.json','watchdog_ready.json','artifact_manifest.json')
absent=safe and all(not (job/n).exists() and not (job/n).is_symlink() for n in controls)
output_names=('outputs','trace','11_future_trace','provenance')
no_outputs=safe and all(not (job/n).exists() and not (job/n).is_symlink() for n in output_names)
try:registration_sha=hashlib.sha256(registration.read_bytes()).hexdigest() if safe and registration.is_file() else None
except OSError:registration_sha=None
report['unsubmitted_job']={'identity':identity,'status':'READ_ONLY_NOT_SUBMITTED' if absent and no_outputs and registration_sha else 'HOLD',
    'registration_sha256':registration_sha,'control_files_absent':absent,'no_outputs':no_outputs}
'''
        if staging_files is not None:
            from .staging_inventory import remote_inventory_code
            extra += remote_inventory_code(identity,staging_files)
        program=program.replace('print(json.dumps(report,sort_keys=True))',extra+'\nprint(json.dumps(report,sort_keys=True))')
    return program


def collect_attestation(*,job_identity=None,staging_files=None):
    started = datetime.now(timezone.utc).isoformat()
    result = subprocess.run([*ssh_client_args(), '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                             '-o', 'UpdateHostKeys=no', '-o', 'ForwardAgent=no', '-o', 'ClearAllForwardings=yes',
                             '-o', 'PermitLocalCommand=no',
                             '-o', 'ConnectTimeout=10', '-o', 'ConnectionAttempts=1', HOST,
                             'PYTHONDONTWRITEBYTECODE=1 ' + PYTHON + ' -B -I -'],
                            input=probe_program(job_identity, staging_files=staging_files) if staging_files is not None else probe_program(job_identity),
                            capture_output=True, text=True, encoding='utf8', timeout=180)
    if result.returncode:
        # SSH errors may include connection metadata. Keep a bounded error class.
        from .cloud_stage import _stage_error_code
        return {'status': 'BLOCKED', 'started_utc': started, 'exit_code': result.returncode,
                'connection_class':_stage_error_code(result.returncode,result.stderr),
                'reason': 'READ_ONLY_SSH_PROBE_FAILED', 'calculation_started': False}
    try:
        report = json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {'status': 'BLOCKED', 'reason': 'INVALID_REMOTE_ATTESTATION', 'calculation_started': False}
    if not isinstance(report,dict):
        return {'status':'BLOCKED','reason':'INVALID_REMOTE_ATTESTATION','calculation_started':False}
    return {'started_utc': started, 'host_alias': HOST, 'status': 'READ_ONLY_OBSERVED',
            'deployment_manifest_sha256': DEPLOYMENT.sha256, **report}
