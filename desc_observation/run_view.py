"""One-snapshot readonly lifecycle view; no automatic physics certification."""
import argparse,json,base64,hashlib,os,re,stat
from pathlib import Path
from datetime import datetime,timezone
from .stream import _load,_status,_table

def _logs(events,raw_logs):
    result={}
    for channel in ('stdout','stderr'):
        matches=[e for e in events if e['event_key']==channel]
        if len(matches)>1:raise ValueError('DUPLICATE_LOG_CHANNEL')
        if not matches:
            result[channel]={'available':False,'reason':'no log event in this snapshot','bytes':None,'sha256':None,'content_base64':None}
            continue
        event=matches[0];payload=event['payload'];raw=raw_logs[event['seq']]
        if payload.get('channel')!=channel:raise ValueError('LOG_CHANNEL_MISMATCH')
        if raw is None:
            if payload.get('read_status') not in ('missing','error') or not payload.get('missing_reason') or payload.get('bytes') is not None or payload.get('log_sha256') is not None:raise ValueError('LOG_MISSING_STATUS_INVALID')
            result[channel]={'available':False,'reason':payload['missing_reason'],'read_status':payload['read_status'],'bytes':None,'sha256':None,'content_base64':None,'event_seq':event['seq'],'captured':payload.get('captured'),'source':'T06 snapshot unavailable-log record'}
        else:
            sha=hashlib.sha256(raw).hexdigest()
            if payload.get('bytes')!=len(raw) or payload.get('read_status','available')!='available' or payload.get('log_sha256',sha)!=sha:raise ValueError('LOG_METADATA_MISMATCH')
            result[channel]={'available':True,'reason':None,'bytes':len(raw),'sha256':sha,'content_base64':base64.b64encode(raw).decode('ascii'),'event_seq':event['seq'],'source':'T06 snapshot log blob','captured':payload.get('captured'),'location':payload.get('location',channel+'.log')}
        result[channel]['copy_status']=payload.get('copy_status','not_recorded')
        result[channel]['copy_error']=payload.get('copy_error')
    return result


def _read_confined(root,run_id,filename):
    # Traverse directories with no-follow openat, never use event-supplied paths.
    root=Path(root).absolute()
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
    fd=os.open('/',flags)
    try:
        for part in root.parts[1:]+(run_id,):
            nxt=os.open(part,flags,dir_fd=fd);os.close(fd);fd=nxt
        f=os.open(filename,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)
        with os.fdopen(f,'rb') as stream:
            before=os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):raise ValueError('ARTIFACT_NOT_REGULAR')
            sha=hashlib.sha256();size=0
            for chunk in iter(lambda:stream.read(1024*1024),b''):sha.update(chunk);size+=len(chunk)
            after=os.fstat(stream.fileno())
            if (before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns):raise ValueError('ARTIFACT_CHANGED_DURING_READ')
            return size,sha.hexdigest()
    finally:os.close(fd)


def _artifacts(database,run_id,output_root,payload):
    expected=((payload or {}).get('worker') or {}).get('result_sha256')
    item={'relative_path':'result.h5','available':False,'expected_sha256':expected,'sha256':None,'bytes':None,'reason':None,'checked_at_utc':datetime.now(timezone.utc).isoformat()}
    if output_root is None:item['reason']='output root not provided; filesystem artifact not verified'
    elif not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}',run_id):raise ValueError('INVALID_ARTIFACT_RUN_ID')
    elif Path(database).absolute()!=Path(output_root).absolute()/run_id/'trajectory.sqlite':raise ValueError('ARTIFACT_RUN_DIRECTORY_MISMATCH')
    elif expected is None:item['reason']='no trusted result digest in execution receipt; file not read'
    elif not re.fullmatch('[a-f0-9]{64}',expected):raise ValueError('INVALID_ARTIFACT_DIGEST')
    else:
        try:
            size,sha=_read_confined(output_root,run_id,'result.h5');item.update(bytes=size,sha256=sha)
            if sha!=expected:item['reason']='ARTIFACT_HASH_MISMATCH'
            else:item.update(available=True,reason=None)
        except FileNotFoundError:item['reason']='ARTIFACT_MISSING'
        except (OSError,ValueError) as exc:item['reason']='ARTIFACT_UNSAFE_OR_UNREADABLE:'+type(exc).__name__
    return {'result':item,'scope':'fixed result.h5 beneath explicit output_root/run_id; filesystem checked after T06 snapshot, not atomic with database'}


def inspect_run(database,run_id,attempt_id,*,output_root=None,include_timeline=False):
    snapshot,events,raw_logs=_load(database,run_id,attempt_id,include_logs=True)
    observation=_status(snapshot,run_id,attempt_id)
    terminal=[e for e in events if e['event_key']=='terminal']
    if len(terminal)>1:raise ValueError('DUPLICATE_TERMINAL')
    execution=[e['payload'] for e in events if e['event_key']=='execution_receipt']
    if len(execution)>1:raise ValueError('DUPLICATE_EXECUTION_RECEIPT')
    payload=execution[0] if execution else None
    worker=payload.get('worker') if payload else None
    if payload is not None and 'logs' in payload:
        if set(payload['logs'])!={'stdout','stderr'}:raise ValueError('EXECUTION_LOG_MANIFEST_INVALID')
        for channel in ('stdout','stderr'):
            logevents=[e for e in events if e['event_key']==channel]
            if len(logevents)!=1 or payload['logs'][channel]!=logevents[0]['payload']:raise ValueError('EXECUTION_LOG_MANIFEST_MISMATCH')
    launches=[e['payload'] for e in events if e['event_key']=='launch']
    requested=None
    if launches:
        config=launches[-1].get('observation')
        if isinstance(config,dict) and type(config.get('enabled')) is bool:requested=config['enabled']
    if terminal and payload is not None:
        end=terminal[0]['payload']
        if end['cost']['wall_seconds']!=payload.get('wall_seconds'):raise ValueError('EXECUTION_TERMINAL_COST_MISMATCH')
        if end['process_outcome']=='completed' and (payload.get('exit_code')!=0 or worker is None or payload.get('error') is not None):raise ValueError('EXECUTION_TERMINAL_MISMATCH')
        if payload.get('scientific_verification')!='not_evaluated':raise ValueError('EXECUTION_SCIENTIFIC_STATUS')
    resources=[{'seq':e['seq'],'event_key':e['event_key'],'payload':e['payload']} for e in events if e['event_key'].startswith(('resource.','classic.resource.'))]
    for resource in resources:
        body=resource['payload']
        if body.get('run_id')!=run_id or body.get('attempt_id')!=attempt_id:raise ValueError('RESOURCE_IDENTITY_MISMATCH')
    if worker is not None:

        from desc_execution.contract import validate_worker_receipt
        validate_worker_receipt(worker)
    logs=_logs(events,raw_logs)
    evidence_complete=payload.get('evidence_complete') if payload else None
    if evidence_complete is not None:
        if type(evidence_complete) is not bool:raise ValueError('EXECUTION_EVIDENCE_STATUS_INVALID')
        derived=all(item['available'] and item.get('copy_status') in ('written','not_recorded') for item in logs.values())
        if evidence_complete!=derived:raise ValueError('EXECUTION_FALSE_COMPLETE')
        if terminal and terminal[0]['payload']['process_outcome']=='completed' and not evidence_complete:raise ValueError('COMPLETED_WITH_INCOMPLETE_EVIDENCE')
    result={'run_id':run_id,'attempt_id':attempt_id,
      'execution':{'state':terminal[0]['payload']['process_outcome'] if terminal else 'running_or_unknown','receipt':payload,'evidence_complete':payload.get('evidence_complete') if payload else None},
      'optimizer':{'available':worker is not None,'success':worker['optimizer_success'] if worker else None,'message':worker['optimizer_message'] if worker else None},
      'observations':{'status':('not_requested' if requested is False and observation['receipt'] is None else observation['observation_status']),'requested':requested,'delivered':observation['delivered'],'receipt':observation['receipt'],'missing_callback_indices':observation['missing_callback_indices'],'table':_table(snapshot[2])},
      'logs':logs,
      'artifacts':_artifacts(database,run_id,output_root,payload),
      'resources':{'available':bool(resources),'events':resources,'missing_reason':None if resources else 'no resource receipt in this T06 snapshot'},
      'physical_validation':{'status':'not_evaluated','reason':'this view does not consume or issue an independent physics certificate'},
      'sealed':snapshot[4],'integrity_scope':observation['integrity_scope'],'snapshot_last_seq':events[-1]['seq'] if events else 0}
    if include_timeline:
        result['provenance']={k:snapshot[0][k] for k in ('task_id','partition','project_sha','upstream_sha','physics_sha256','gate_sha256')}
        result['timeline']=[{'seq':e['seq'],'time_utc':e['time_utc'],'kind':e['event_key'],'category':e['category'],'producer':e['producer']} for e in events]
    return result

def main():
 p=argparse.ArgumentParser();p.add_argument('database');p.add_argument('run_id');p.add_argument('attempt_id');p.add_argument('--output-root');p.add_argument('--raw-log',choices=['stdout','stderr']);a=p.parse_args()
 result=inspect_run(a.database,a.run_id,a.attempt_id,output_root=a.output_root)
 if a.raw_log:
    import sys
    log=result['logs'][a.raw_log]
    if not log['available']:raise SystemExit('LOG_UNAVAILABLE: '+log['reason'])
    sys.stdout.buffer.write(base64.b64decode(log['content_base64']))
 else:print(json.dumps(result,indent=2))
if __name__=='__main__':main()
