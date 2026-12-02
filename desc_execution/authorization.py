"""Operator-owned run cards. No card shipped by this project authorizes a solve."""
import json,os,stat,hashlib,re,subprocess,sqlite3
from pathlib import Path
from .contract import digest,UPSTREAM
from task_service.service import Fault

def read_card(backend):
    if not backend.get('run_card_file') or not backend.get('run_card_sha256'):raise Fault('SCIENTIFIC_RUN_CARD_NOT_APPROVED')
    path=Path(backend['run_card_file'])
    if not path.is_absolute():raise Fault('RUN_CARD_PATH')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,'rb') as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077 or st.st_size>65536:raise Fault('RUN_CARD_PERMISSIONS')
        raw=f.read()
    if hashlib.sha256(raw).hexdigest()!=backend['run_card_sha256']:raise Fault('RUN_CARD_DIGEST')
    card=json.loads(raw)
    required={'schema','approved','request_ids','candidate_sha256','resources','observation','source_commit','code_sha256','service_database','output_root'}
    if isinstance(card,dict) and card.get('schema')=='classic-run-card/v2':
        required |= {'request', 'project_sha'}
    if not isinstance(card,dict) or set(card)!=required or card['schema'] not in ('classic-run-card/v1','classic-run-card/v2') or card['approved'] is not True:raise Fault('SCIENTIFIC_RUN_CARD_NOT_APPROVED')
    if not isinstance(card['request_ids'],list) or not card['request_ids'] or len(set(card['request_ids']))!=len(card['request_ids']) or any(not isinstance(x,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}',x) for x in card['request_ids']):raise Fault('RUN_CARD_REQUESTS')
    for key in ('service_database','output_root'):
        if not isinstance(card[key],str) or not Path(card[key]).is_absolute() or str(Path(card[key]).resolve())!=card[key]:raise Fault('RUN_CARD_PATH')
    if str(Path(backend['output_root']).resolve())!=card['output_root']:raise Fault('RUN_CARD_OUTPUT_ROOT')
    limits=card['resources']
    if not isinstance(limits,dict) or set(limits)!={'wall_seconds','cpu_percent','memory_bytes','swap_bytes'}:raise Fault('RUN_CARD_RESOURCES')
    if any(type(v)!=int for v in limits.values()) or not 1<=limits['wall_seconds']<=600 or not 1<=limits['cpu_percent']<=200 or not 64*1024**2<=limits['memory_bytes']<=5*1024**3 or limits['swap_bytes']!=0:raise Fault('RUN_CARD_RESOURCES')
    obs=card['observation']
    if not isinstance(obs,dict) or set(obs)!={'enabled','build_lock'} or type(obs['enabled'])!=bool:raise Fault('RUN_CARD_OBSERVATION')
    if not obs['enabled'] and obs['build_lock'] is not None:raise Fault('RUN_CARD_OBSERVATION')
    if obs['enabled'] and (not isinstance(obs['build_lock'],dict) or set(obs['build_lock'])!={'wrapper_sha256','upstream_sha'} or obs['build_lock']['upstream_sha']!=UPSTREAM):raise Fault('RUN_CARD_OBSERVATION')
    return card

def interpreter_identity(executable):
    """Query the selected interpreter, preserving its venv invocation path."""
    invoked=os.path.abspath(os.fspath(executable))
    script=r"""
import sys,json,hashlib,importlib.metadata as m
from pathlib import Path
packages=sorted((d.metadata.get('Name','').lower().replace('_','-'),d.version) for d in m.distributions())
raw=json.dumps(packages,separators=(',',':')).encode()
cfg=Path(sys.prefix)/'pyvenv.cfg'
print(json.dumps({'executable':sys.executable,'prefix':sys.prefix,'base_prefix':sys.base_prefix,'version':sys.version,'pyvenv_cfg_sha256':hashlib.sha256(cfg.read_bytes()).hexdigest() if cfg.is_file() else None,'installed':packages,'installed_sha256':hashlib.sha256(raw).hexdigest(),'required_versions':{k:next((v for n,v in packages if n==k),None) for k in ('jax','jaxlib','numpy','desc-opt')}}))
"""
    try:
        result=subprocess.run([invoked,'-I','-c',script],capture_output=True,text=True,timeout=30,check=True,env={'PATH':'/usr/bin:/bin','PYTHONNOUSERSITE':'1'})
        identity=json.loads(result.stdout)
    except (OSError,subprocess.SubprocessError,ValueError) as exc:raise Fault('PYTHON_IDENTITY_UNAVAILABLE') from exc
    identity['invocation_path']=invoked
    return identity


def candidate_payload(physics_sha,plan,gate_sha,backend,card):
    return dict(physics_sha=physics_sha,plan=plan,gate_sha=gate_sha,python=os.path.abspath(backend['python']),python_identity=interpreter_identity(backend['python']),source=str(Path(backend['source']).resolve()),source_commit=card['source_commit'],output_root=card['output_root'],service_database=card['service_database'],resources=card['resources'],observation=card['observation'])

def execution_code_hashes():
    root=Path(__file__).resolve().parents[1]
    required={'desc_execution/worker.py','desc_execution/resource_worker.py','desc_execution/resources.py','desc_execution/authorization.py','desc_execution/supervisor.py','desc_execution/contract.py','desc_execution/service.py','native_tools/trajectory.py'}
    required|={'desc_observation/observer.py','desc_observation/stream.py'}
    if (root/'desc_observation/worker_bridge.py').exists():required.add('desc_observation/worker_bridge.py')
    return {name: hashlib.sha256((root/name).read_bytes()).hexdigest() for name in sorted(required)}


def check_request_binding(card, request):
    if card.get('schema') == 'classic-run-card/v2' and card['request'] != request:
        raise Fault('RUN_CARD_REQUEST_CHANGED')


def validate_card(backend,physics_sha,plan,gate_sha,request_id):
    card=read_card(backend)
    if request_id not in card['request_ids'] or digest(candidate_payload(physics_sha,plan,gate_sha,backend,card))!=card['candidate_sha256']:raise Fault('RUN_CARD_NOT_AUTHORIZED')
    if plan['wall_seconds']!=card['resources']['wall_seconds'] or plan['cpu_threads']*100!=card['resources']['cpu_percent']:raise Fault('RUN_CARD_PLAN_RESOURCES')
    hashes=execution_code_hashes()
    if not isinstance(card['code_sha256'],dict) or set(card['code_sha256'])!=set(hashes):raise Fault('RUN_CARD_CODE_LOCK')
    if card['code_sha256']!=hashes:raise Fault('RUN_CARD_CODE_CHANGED')
    if card['schema']=='classic-run-card/v2':
        from .service import project_source_sha
        if card['project_sha'] != project_source_sha():raise Fault('RUN_CARD_PROJECT_CHANGED')
    source=Path(backend['source']).resolve()
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=source,text=True).strip()!=card['source_commit'] or subprocess.check_output(['git','status','--porcelain'],cwd=source,text=True).strip():raise Fault('BACKEND_SOURCE_CHANGED')
    if card['observation']['enabled']:
        subprocess.run(['git','merge-base','--is-ancestor',UPSTREAM,card['source_commit']],cwd=source,check=True,capture_output=True)
        changed=subprocess.check_output(['git','diff','--name-only',UPSTREAM,card['source_commit']],cwd=source,text=True).splitlines()
        if changed!=['desc/optimize/_desc_wrappers.py']:raise Fault('OBSERVER_SOURCE_SCOPE')
        path=source/'desc/optimize/_desc_wrappers.py'
        if hashlib.sha256(path.read_bytes()).hexdigest()!=card['observation']['build_lock']['wrapper_sha256']:raise Fault('OBSERVER_BUILD_CHANGED')
    elif card['source_commit']!=UPSTREAM:raise Fault('ORIGINAL_SOURCE_REQUIRED')
    return card

def validate_manifest(manifest,output):
    from .contract import validate
    validate(manifest['physics'],manifest['plan'])
    if digest({'source_kind':'physical-input','spec':manifest['physics']})!=manifest['physics_sha']:raise Fault('RUN_PHYSICS_DIGEST')
    b=manifest['backend'];card=validate_card(b,manifest['physics_sha'],manifest['plan'],manifest['gate_sha'],manifest['request']['request_id'])
    check_request_binding(card,manifest['request'])
    if manifest.get('service_database')!=card['service_database']:raise Fault('RUN_SERVICE_DATABASE')
    output=Path(output).resolve();run=manifest['run_id']
    from task_service.service import ident
    ident(run)
    if output!=Path(b['output_root']).resolve()/run:raise Fault('RUN_OUTPUT_IDENTITY')
    expected={'run_id':run,'attempt_id':run+'-a1','trajectory_database':str(output/'trajectory.sqlite')}
    if manifest.get('backend_build')!={'source_commit':card['source_commit']}:raise Fault('RUN_BUILD_IDENTITY')
    if manifest.get('execution')!=expected or manifest.get('observation')!=card['observation']:raise Fault('RUN_EXECUTION_IDENTITY')
    return card


def verify_dispatch_snapshot(manifest):
    """Before worker import, bind the immutable manifest to authorized service DB."""
    from urllib.parse import quote
    path=Path(manifest['service_database']).resolve()
    with sqlite3.connect('file:'+quote(str(path),safe='/')+'?mode=ro',uri=True) as db:
        row=db.execute('SELECT snapshot,sha,state FROM desc_runs WHERE id=?',(manifest['run_id'],)).fetchone()
    if row is None or row[2]!='unknown' or digest(json.loads(row[0]))!=row[1] or json.loads(row[0])!=manifest:raise Fault('DISPATCH_SNAPSHOT_MISMATCH')
