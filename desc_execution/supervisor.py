"""Fixed detached supervisor. Never resubmits a worker after uncertainty."""
import sys,json,time,os,subprocess,hashlib,stat
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from desc_execution.service import DescService
from desc_execution.contract import encoded,UPSTREAM,validate_worker_receipt
from native_tools.trajectory import Recorder

def supervise(service,run):
 row=service.get_desc(run);m=json.loads(row['snapshot']);b=service.backend();policy=service._policy('execute')
 with service._db() as db:
  gate,_=service._object(db,m['request']['gate_id'],'gate')
 if gate['protocol_sha256'] not in policy['allowed_gate_sha256']:raise ValueError('GATE_NOT_AUTHORIZED')
 if b!=m['backend']:raise ValueError('AUTHORIZATION_CHANGED')
 out=Path(b['output_root']).resolve()/run
 # Exclusive claim independent of PID timing; a second supervisor cannot execute.
 claim=out/'worker.claim';fd=os.open(claim,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600);os.close(fd)
 manifest=out/'manifest.json';manifest.write_text(encoded(m))
 rec=Recorder(out/'trajectory.sqlite');rec.create(dict(task_id=m['request']['task_id'],run_id=run,attempt_id=run+'-a1',project_sha=m['project_sha'],upstream_sha=UPSTREAM,physics_sha256=m['physics_sha'],gate_sha256=m['gate_sha'],environment={'python':b['python'],'source':b['source']},plan=m['plan'],units={'length':'m','pressure':'Pa','flux':'Wb'},permission_scope='operator-run-card',partition='development'))
 rec.append(run,'launch','State',{'run_id':run,'attempt_id':run+'-a1','seq':1,'source':'desc_execution','phase':'launch','observations':{},'observation':m.get('observation',{'enabled':False,'build_lock':None}),'missing':{'iteration':'observer not yet integrated'}},producer='supervisor')
 from desc_execution.authorization import validate_manifest
 from desc_execution.resources import ClassicResourceRun
 validate_manifest(m,out)
 def authorize():
  current=service.backend();policy=service._policy('execute')
  if current!=b:raise ValueError('AUTHORIZATION_CHANGED')
  with service._db() as db:gate,_=service._object(db,m['request']['gate_id'],'gate')
  if gate['protocol_sha256'] not in policy['allowed_gate_sha256']:raise ValueError('GATE_NOT_AUTHORIZED')
  validate_manifest(m,out)
 start=time.monotonic();error=None;code=None;resource_receipt=None
 resource=ClassicResourceRun(out,m,rec,authorize)
 try:
  resource.start();resource_receipt=resource.finish()
  controller=resource_receipt['systemd']
  if controller.get('Result')=='timeout':error='wall_timeout'
  elif controller.get('ExecMainCode')=='1':code=int(controller['ExecMainStatus'])
  else:error='RESOURCE_PROCESS_'+controller.get('Result','unknown')
 except Exception as exc:
  error='RESOURCE_EXECUTION:'+type(exc).__name__+':'+str(exc)
  resource._cleanup_owned()
  rec.append(run,'resource.unconfirmed','State',{'run_id':run,'attempt_id':run+'-a1','error':error,'wall_seconds':time.monotonic()-start,'resources_released':False,'cleanup':list(resource.cleanup),'reconciliation_required':True},producer='supervisor')
  return {'state':'unknown','error':error,'scientific_verification':'not_evaluated','resources_released':False}
 elapsed=time.monotonic()-start
 logs={}
 for channel in ('stdout','stderr'):
  logpath=out/'resource'/(channel+'.log');raw=None;status='available';reason=None
  try:
   # No-follow each owned directory/file hop; do not ingest a foreign log target.
   directory=os.open(out/'resource',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
   try:
    fd=os.open(channel+'.log',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=directory)
    with os.fdopen(fd,'rb') as stream:
     if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):raise OSError('LOG_NOT_REGULAR')
     raw=stream.read()
   finally:os.close(directory)
  except FileNotFoundError:status='missing';reason='log file does not exist'
  except OSError as exc:status='error';reason=type(exc).__name__+': '+str(exc)
  copy_status='not_attempted';copy_error=None
  if raw is not None:
   try:
    parent=os.open(out,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
     fd=os.open(channel+'.log',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=parent)
     with os.fdopen(fd,'wb') as target:target.write(raw)
    finally:os.close(parent)
    copy_status='written'
   except OSError as exc:copy_status='error';copy_error=type(exc).__name__+': '+str(exc)
  payload={'channel':channel,'captured':'post-exit','read_status':status,'missing_reason':reason,'bytes':None if raw is None else len(raw),'log_sha256':None if raw is None else hashlib.sha256(raw).hexdigest(),'location':'resource/'+channel+'.log','copy_status':copy_status,'copy_error':copy_error}
  logs[channel]=payload;rec.append(run,channel,'Observation',payload,producer='supervisor',log=raw)
 evidence_complete=all(value['read_status']=='available' and value['copy_status']=='written' for value in logs.values())
 state='failed';worker=None;receipt_artifact=None
 if error is None and code!=0:error='WORKER_EXIT_NONZERO:'+str(code)
 if code==0 and error is None:
  try:
   raw=(out/'receipt.json').read_bytes()
   receipt_artifact={'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}
   try:worker=json.loads(raw)
   except (json.JSONDecodeError,UnicodeDecodeError) as exc:raise ValueError('WORKER_RECEIPT_INVALID_JSON') from exc
   validate_worker_receipt(worker)
   if not (out/'result.h5').is_file():raise ValueError('WORKER_RESULT_MISSING')
   if worker['result_sha256']!=hashlib.sha256((out/'result.h5').read_bytes()).hexdigest():raise ValueError('WORKER_RESULT_HASH_MISMATCH')
   state='completed'
  except FileNotFoundError:error='WORKER_RECEIPT_MISSING'
  except OSError as exc:error='WORKER_RECEIPT_IO:'+type(exc).__name__
  except ValueError as exc:error=str(exc)
 if not evidence_complete:
  error=error or 'LOG_EVIDENCE_INCOMPLETE';state='failed'
 receipt={'evidence_complete':evidence_complete,'logs':logs,'process_result':{'exit_code':code,'resource_result':resource_receipt['systemd'].get('Result')},'exit_code':code,'wall_seconds':elapsed,'error':error,'scientific_verification':'not_evaluated'}
 if resource_receipt is not None:receipt['resource']=resource_receipt
 if receipt_artifact is not None:receipt['worker_receipt_artifact']=receipt_artifact
 if worker is not None and (state=='completed' or error=='LOG_EVIDENCE_INCOMPLETE'):receipt['worker']=worker
 rec.append(run,'execution_receipt','Provenance',receipt,producer='supervisor')
 rec.finish(run,outcome=state,wall_seconds=elapsed,reason=error or 'worker process exit, not scientific acceptance',unavailable={})
 receipt['trajectory_seal']=rec.seal(run)
 with service._db() as db:
  service._desc_run(db,run)
  db.execute('UPDATE desc_runs SET state=?,receipt=? WHERE id=?',(state,encoded(receipt),run))
 return receipt
if __name__=='__main__':supervise(DescService(*sys.argv[1:4]),sys.argv[4])
