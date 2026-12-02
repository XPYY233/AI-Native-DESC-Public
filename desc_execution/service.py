"""T04-backed fixed DESC execution. Trusted local operator policy, no MCP exposure."""
import os,json,sqlite3,stat,subprocess,sys,uuid,time,hashlib
from pathlib import Path
import base64
import importlib.metadata as metadata
import re
from task_service.service import Service,ident,Fault
from .contract import validate,digest,encoded,UPSTREAM,validate_worker_receipt

def project_source_sha():
    """Identify the checkout or verify the installed candidate before recording its SHA."""
    root = Path(__file__).resolve().parents[1]
    # The scientific interpreter can load the project from a separate service
    # installation. Inspect only that installation without exposing its libraries
    # to the solver's Python import path.
    installed = list(metadata.Distribution.discover(name='ai-native-desc', path=[str(root)]))
    if len(installed) > 1:
        raise Fault('PROJECT_BUILD_INTEGRITY')
    dist = installed[0] if installed else None
    if dist is None or Path(dist.locate_file('')).resolve() != root:
        if (root / '.git').exists() and (root / 'source-revision.txt').is_file():
            return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
        raise Fault('PROJECT_BUILD_IDENTITY_UNAVAILABLE')

    manifest_name = 'task_service/candidate_build.json'
    generated = {manifest_name}
    packages = {'task_service', 'desc_execution', 'desc_observation', 'native_tools', 'mcp_adapter'}
    try:
        actual = {}
        for entry in dist.files or ():
            if entry.parts[0] not in packages or '__pycache__' in entry.parts:
                continue
            if entry.hash is None or entry.hash.mode != 'sha256':
                raise ValueError('invalid installed file record')
            data = Path(dist.locate_file(entry)).read_bytes()
            digest = hashlib.sha256(data).digest()
            if base64.urlsafe_b64encode(digest).rstrip(b'=').decode() != entry.hash.value:
                raise ValueError('installed file differs from its wheel record')
            actual[str(entry)] = digest.hex()
            if str(entry) == manifest_name:
                manifest = json.loads(data)
        if not (generated | {'desc_execution/service.py', 'task_service/service.py'}) <= actual.keys():
            raise ValueError('missing runtime identity files')
        sha = manifest['source_sha']
        expected = manifest['source_files_sha256']
        if (not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}', sha)
                or manifest.get('scientific_backend_bundled') is not False
                or not isinstance(expected, dict) or set(expected) != (actual.keys() - generated)
                or any(expected[path] != actual[path] for path in actual.keys() - generated)):
            raise ValueError('candidate source manifest does not match installed payload')
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise Fault('PROJECT_BUILD_INTEGRITY') from exc
    return sha


def supervisor_environment():
 """Fixed same-user systemd bus; never inherit caller credentials or addresses."""
 uid=os.getuid();runtime=Path('/run/user')/str(uid);bus=runtime/'bus'
 try:
  directory=os.lstat(runtime);endpoint=os.lstat(bus)
 except OSError as exc:raise Fault('USER_BUS_UNAVAILABLE') from exc
 if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid!=uid or directory.st_mode&0o077
     or not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_uid!=uid):raise Fault('UNSAFE_USER_BUS')
 env={'PATH':'/usr/bin:/bin','XDG_RUNTIME_DIR':str(runtime),'DBUS_SESSION_BUS_ADDRESS':'unix:path='+str(bus)}
 try:
  check=subprocess.run(['/usr/bin/systemctl','--user','show','--property=ControlGroup'],env=env,capture_output=True,text=True,timeout=10)
 except (OSError,subprocess.TimeoutExpired) as exc:raise Fault('USER_BUS_UNAVAILABLE') from exc
 if check.returncode or not check.stdout.startswith('ControlGroup='):raise Fault('USER_BUS_UNAVAILABLE')
 return env

class DescService(Service):
 def __init__(self,database,policy,backend_policy):
  super().__init__(database,policy);self.backend_policy=Path(backend_policy).absolute()
  with self._db() as db:
   db.executescript("""CREATE TABLE IF NOT EXISTS desc_runs(id TEXT PRIMARY KEY, request_id TEXT UNIQUE, snapshot TEXT NOT NULL, sha TEXT NOT NULL, state TEXT NOT NULL, supervisor_pid INTEGER, receipt TEXT);
   CREATE TRIGGER IF NOT EXISTS desc_snapshot_immutable BEFORE UPDATE OF snapshot,sha ON desc_runs BEGIN SELECT RAISE(ABORT,'IMMUTABLE'); END;""")
 def _backend_identity(self):
  fd=os.open(self.backend_policy,os.O_RDONLY|os.O_NOFOLLOW)
  with os.fdopen(fd) as f:
   st=os.fstat(f.fileno())
   if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077:raise Fault('UNSAFE_BACKEND_POLICY')
   b=json.load(f)
  if set(b)-{'resource_probe_limits','run_card_file','run_card_sha256'}!={'enabled','python','source','upstream_sha','allowed_manifests','output_root','max_wall_seconds','max_cpu_threads'} or b['enabled'] is not True:raise Fault('BACKEND_NOT_AUTHORIZED')
  if b['upstream_sha']!=UPSTREAM or not Path(b['python']).is_absolute() or not Path(b['python']).is_file():raise Fault('BACKEND_IDENTITY')
  source=Path(b['source']).resolve()
  head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=source,text=True).strip()
  from .authorization import read_card
  expected=read_card(b)['source_commit'] if b.get('run_card_file') else UPSTREAM
  if head!=expected or subprocess.check_output(['git','status','--porcelain'],cwd=source,text=True).strip():raise Fault('BACKEND_SOURCE_CHANGED')
  return b
 def backend(self):
  b=self._backend_identity()
  from .authorization import read_card
  read_card(b)
  return b
 def resource_preflight(self,mode='complete'):
  """Operator-only bounded fixture through the same policy/source boundary.

  It cannot accept commands, limits, or output paths from a client. This is not
  submit_desc and does not allocate a scientific run or change physical identity.
  """
  self._policy('execute');b=self._backend_identity()
  if b.get('resource_probe_limits')!={'memory_bytes':134217728,'swap_bytes':0,'cpu_percent':100,'wall_seconds':10}:raise Fault('PROBE_BUDGET_NOT_AUTHORIZED')
  if b['max_wall_seconds']<10 or b['max_cpu_threads']<1:raise Fault('PROBE_BUDGET_NOT_AUTHORIZED')
  from .resources import ResourceRun
  from native_tools.trajectory import Recorder
  root=Path(b['output_root']).resolve();run='preflight-'+uuid.uuid4().hex;attempt=run+'-a1'
  project_sha=project_source_sha()
  recorder=Recorder(root/'resource-trajectories.sqlite')
  recorder.create(dict(task_id='resource-engineering',run_id=run,attempt_id=attempt,
    project_sha=project_sha,upstream_sha=UPSTREAM,
    physics_sha256=digest({'fixture':mode,'scientific':False}),gate_sha256=digest(b['resource_probe_limits']),
    environment={'python':sys.executable,'source':b['source']},plan=b['resource_probe_limits'],units={'memory':'bytes','wall':'seconds'},permission_scope='operator-resource-probe',partition='engineering'))
  def authorize():
   self._policy('execute')
   if self._backend_identity()!=b:raise Fault('BACKEND_AUTHORIZATION_CHANGED')
  probe=ResourceRun(root/run,mode,recorder=recorder,run_id=run,attempt_id=attempt,authorize=authorize)
  return probe.start()

 def submit_desc(self,request,plan):
  if set(request)!={'task_id','gate_id','request_id'}:raise Fault('INVALID_REQUEST')
  for v in request.values():ident(v)
  self._policy('submit');b=self.backend()
  with self._db() as db:
   policy=self._policy('submit')
   p,ph=self._object(db,request['task_id'],'physics');g,ga=self._object(db,request['gate_id'],'gate')
   if g['protocol_sha256'] not in policy['allowed_gate_sha256']:raise Fault('GATE_NOT_AUTHORIZED')
   if p['source_kind']!='physical-input':raise Fault('HISTORY_VIEW_ONLY')
   validate(p['spec'],plan)
   candidate={'physics_sha':ph,'plan':plan,'gate_sha':ga}
   if digest(candidate) not in b['allowed_manifests'] or plan['wall_seconds']>b['max_wall_seconds'] or plan['cpu_threads']>b['max_cpu_threads']:raise Fault('RUN_CARD_NOT_AUTHORIZED')
   from .authorization import validate_card
   card=validate_card(b,ph,plan,ga,request['request_id'])
   if card is None:raise Fault('SCIENTIFIC_RUN_CARD_NOT_APPROVED')
   from .authorization import check_request_binding
   check_request_binding(card,request)
   if card.get('service_database')!=str(self.database.resolve()):raise Fault('RUN_SERVICE_DATABASE')
   manifest={'request':request,'physics':p['spec'],'physics_sha':ph,'plan':plan,'gate_sha':ga,'backend':b,'service_database':str(self.database.resolve()),'project_sha':project_source_sha()}
   manifest['observation']=card['observation']
   manifest['backend_build']={'source_commit':card['source_commit']}
   old=db.execute('SELECT * FROM desc_runs WHERE request_id=?',(request['request_id'],)).fetchone()
   if old:
    manifest['run_id']=old['id']
    manifest['execution']={'run_id':old['id'],'attempt_id':old['id']+'-a1','trajectory_database':str(Path(b['output_root']).resolve()/old['id']/'trajectory.sqlite')}
    if old['sha']!=digest(manifest):raise Fault('REQUEST_CONFLICT')
    return self._desc_run(db,old['id'])
   if db.execute('SELECT COUNT(*) FROM desc_runs').fetchone()[0]>=policy['max_runs']:raise Fault('RUN_QUOTA_EXCEEDED')
   # Replay above has already revalidated policy, card and immutable identity.
   # A user bus is required only for a NEW dispatch, before its intent is saved.
   supervisor_env=supervisor_environment()
   run='desc-'+uuid.uuid4().hex
   manifest['run_id']=run
   manifest['execution']={'run_id':run,'attempt_id':run+'-a1','trajectory_database':str(Path(b['output_root']).resolve()/run/'trajectory.sqlite')}
   sha=digest(manifest)
   db.execute('INSERT INTO desc_runs VALUES (?,?,?,?,?,?,?)',(run,request['request_id'],encoded(manifest),sha,'unknown',None,None))
  # Unknown intent committed before launch. Retrying will never launch again.
  root=Path(b['output_root']).resolve();root.mkdir(parents=True,exist_ok=True);out=root/run;out.mkdir()
  with (out/'supervisor.log').open('xb') as log:
   proc=subprocess.Popen([sys.executable,'-I',str(Path(__file__).with_name('supervisor.py')),str(self.database),str(self.policy),str(self.backend_policy),run],stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True,env=supervisor_env)
  with self._db() as db:db.execute('UPDATE desc_runs SET supervisor_pid=? WHERE id=?',(proc.pid,run))
  return self.get_desc(run)
 def _desc_run(self,db,run):
  row=db.execute('SELECT * FROM desc_runs WHERE id=?',(ident(run),)).fetchone()
  if row is None:raise Fault('NOT_FOUND')
  saved=json.loads(row['snapshot'])
  if digest(saved)!=row['sha'] or saved.get('run_id')!=run or saved['request']['request_id']!=row['request_id']:raise Fault('RUN_INTEGRITY')
  _,ph=self._object(db,saved['request']['task_id'],'physics');_,ga=self._object(db,saved['request']['gate_id'],'gate')
  if ph!=saved['physics_sha'] or ga!=saved['gate_sha']:raise Fault('RUN_REFERENCE_MISMATCH')
  if row['state'] not in ('unknown','completed','failed'):raise Fault('RUN_STATE_INTEGRITY')
  if (row['state']=='unknown')!=(row['receipt'] is None):raise Fault('RUN_STATE_INTEGRITY')
  if row['receipt'] is not None:
   receipt=json.loads(row['receipt']);out=Path(saved['backend']['output_root']).resolve()/run
   if receipt.get('scientific_verification')!='not_evaluated':raise Fault('RECEIPT_INTEGRITY')
   from native_tools.trajectory import Recorder
   recorder=Recorder(out/'trajectory.sqlite');recorder.verify(run,receipt['trajectory_seal']['sha256'])
   events=[];cursor=0
   while True:
    page=recorder.read(run,after_seq=cursor,limit=1000);events.extend(page['events'])
    if not page['has_more']:break
    cursor=page['next_seq']
   sealed_receipts=[event['payload'] for event in events if event['event_key']=='execution_receipt']
   if sealed_receipts!=[{k:v for k,v in receipt.items() if k!='trajectory_seal'}]:raise Fault('RECEIPT_INTEGRITY')
   terminal=[event['payload'] for event in events if event['category']=='Outcome']
   if len(terminal)!=1:raise Fault('TERMINAL_INTEGRITY')
   end=terminal[0]
   if end['process_outcome']!=row['state'] or end['cost']['wall_seconds']!=receipt.get('wall_seconds') or end['reason']!=(receipt.get('error') or 'worker process exit, not scientific acceptance'):raise Fault('TERMINAL_INTEGRITY')
   if row['state']=='completed':
    worker=receipt.get('worker',{})
    try:validate_worker_receipt(worker)
    except ValueError as exc:raise Fault('RECEIPT_INTEGRITY') from exc
    if worker!=json.loads((out/'receipt.json').read_text()) or worker.get('result_sha256')!=hashlib.sha256((out/'result.h5').read_bytes()).hexdigest() or receipt['exit_code']!=0:raise Fault('RECEIPT_INTEGRITY')
  result=dict(row);result['scientific_verification']='not_evaluated';return result
 def get_desc(self,run):
  self._policy()
  with self._db() as db:return self._desc_run(db,run)
