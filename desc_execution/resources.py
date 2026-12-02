"""Linux cgroup-v2/systemd-user witness for fixed bounded engineering workers.

Not a general command runner. Scientific dispatch remains gated separately.
"""
import json,os,re,subprocess,sys,time,uuid,hashlib,sqlite3,stat
from datetime import datetime,timezone
from pathlib import Path

class ResourceFault(ValueError):pass

# XLA creates helper threads in addition to the CPU-affined execution pool.
CLASSIC_TASKS_MAX = 64

def checked(args):
    p=subprocess.run(args,capture_output=True,text=True,timeout=15)
    if p.returncode:raise ResourceFault('RESOURCE_COMMAND_FAILED: '+p.stderr.strip())
    return p.stdout

def properties(unit):
    text=checked(['systemctl','--user','show',unit,'--property=LoadState,ActiveState,SubState,Result,ExecMainCode,ExecMainStatus,MainPID,ControlGroup,InvocationID,CPUUsageNSec,MemoryPeak,MemoryMax,MemorySwapMax,RuntimeMaxUSec,CPUQuotaPerSecUSec,KillMode,TasksCurrent,TasksMax,CPUAffinity'])
    return dict(line.split('=',1) for line in text.splitlines() if '=' in line)

def duration_microseconds(text):
    """Parse systemd duration display exactly, never using float tolerance.

    Explicit units are required. Unknown/infinity/negative/exponent forms and
    fractional microseconds fail closed rather than rounding a resource bound.
    """
    from fractions import Fraction
    if not isinstance(text,str) or not text.strip() or len(text)>256:
        raise ResourceFault('RESOURCE_DURATION_INVALID')
    units={'us':1,'µs':1,'μs':1,'usec':1,'ms':1000,'msec':1000,
           's':1000000,'sec':1000000,'min':60000000,'m':60000000,
           'h':3600000000,'hr':3600000000,'d':86400000000,'day':86400000000,
           'w':604800000000,'week':604800000000}
    token=re.compile(r'([0-9]+(?:\.[0-9]+)?)\s*(usec|msec|week|day|min|sec|hr|us|µs|μs|ms|s|m|h|d|w)')
    value=Fraction(0);position=0;text=text.strip()
    while position<len(text):
        match=token.match(text,position)
        if match is None:raise ResourceFault('RESOURCE_DURATION_INVALID')
        value+=Fraction(match[1])*units[match[2]]
        position=match.end()
        while position<len(text) and text[position].isspace():position+=1
    if value.denominator!=1:raise ResourceFault('RESOURCE_DURATION_INVALID')
    return value.numerator

def verify_duration(actual,wall_seconds):
    if type(wall_seconds)!=int or not 1<=wall_seconds<=600:
        raise ResourceFault('RESOURCE_DURATION_INVALID_BUDGET')
    if duration_microseconds(actual)!=wall_seconds*1000000:
        raise ResourceFault('RESOURCE_DURATION_MISMATCH')


def verify_kernel(witness,limits):
    try:
        quota,period=map(int,witness['cpu.max'].split())
        ok=quota==limits['cpu_percent']*period//100 and int(witness['memory.max'])==limits['memory_bytes'] and int(witness['memory.swap.max'])==0
    except (KeyError,ValueError,TypeError):ok=False
    if not ok:raise ResourceFault('RESOURCE_LIMIT_MISMATCH')

TELEMETRY_FIELDS=('pids.events','pids.events.local','pids.current','pids.peak','memory.events','memory.current','memory.peak')

def cgroup_diagnostics(path):
    """Only this unit directory; missing/unreadable never means zero.

    Raw kernel values are retained, not interpreted as proof of a root cause.
    No parent fallback, process launch, limit change, or writes to cgroupfs.
    """
    result={}
    try:directory=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    except OSError as exc:
        return {name:{'available':False,'value':None,'reason':type(exc).__name__+': unit directory unavailable'} for name in TELEMETRY_FIELDS}
    try:
        for name in TELEMETRY_FIELDS:
            try:
                fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=directory)
                with os.fdopen(fd,'r') as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):raise ValueError('not a regular controller file')
                    value=stream.read(65537)
                    if len(value)>65536:raise ValueError('controller value too large')
                result[name]={'available':True,'value':value.strip(),'reason':None}
            except (OSError,ValueError,UnicodeError) as exc:
                result[name]={'available':False,'value':None,'reason':type(exc).__name__+': controller value unavailable'}
    finally:os.close(directory)
    return result

class ResourceRun:
    """Caller owns this object; only fixed fixture kinds can be started.

    No automatic replay after caller uncertainty. Unit name and InvocationID
    identify cancellation, never an arbitrary user-supplied unit string.
    """
    def __init__(self,output,mode='complete',*,wall_seconds=10,cpu_percent=100,memory_bytes=128*1024**2,recorder=None,run_id=None,attempt_id=None,authorize=None):
        if mode not in ('complete','hold','timeout'):raise ResourceFault('FIXED_WORKER_ONLY')
        if type(wall_seconds)!=int or not 1<=wall_seconds<=10 or type(cpu_percent)!=int or not 1<=cpu_percent<=100 or type(memory_bytes)!=int or not 64*1024**2<=memory_bytes<=128*1024**2:raise ResourceFault('INVALID_BOUNDED_LIMITS')
        if authorize is not None and not callable(authorize):raise ResourceFault("INVALID_AUTHORIZER")
        self.authorize=authorize
        self.recorder=recorder;self.run_id=run_id;self.attempt_id=attempt_id
        self._receipt=None;self.diagnostics=[];self.last_valid={};self._worker_sample_hash=None;self._wait_samples=0;self._last_wait_sample=0.
        if recorder is not None:self._check_record_identity()
        elif run_id is not None or attempt_id is not None:raise ResourceFault('RECORDER_REQUIRED')
        self.output=Path(output).resolve();self.mode=mode
        self.limits=dict(wall_seconds=wall_seconds,cpu_percent=cpu_percent,memory_bytes=memory_bytes,swap_bytes=0)
        self.unit='desc-resource-'+uuid.uuid4().hex+'.service';self._unit=self.unit;self.invocation=None;self.started=None;self.cancelled=False;self.pre_cancel=None;self.stop_confirmed=False;self.cleanup=[]
    def _capture_diagnostics(self,phase,current=None):
        # Diagnostic faults must not replace the original execution exception.
        entry={'phase':phase,'unit':self._unit,'invocation':self.invocation,
               'sampled_at_utc':datetime.now(timezone.utc).isoformat(),'sampled_monotonic_ns':time.monotonic_ns(),
               'source':'supervisor','terminal_exact':False,'sample_age_at_receipt_seconds':None,
               'elapsed_seconds':None if self.started is None else time.monotonic()-self.started,
               'scope':'unit-local current observation, not root-cause attribution',
               'verified_cgroup_path':str(self.cgroup) if hasattr(self,'cgroup') else None,
               'current_control_group':None if current is None else current.get('ControlGroup')}
        reason=None
        try:
            if self.unit!=self._unit or not self.invocation or not hasattr(self,'cgroup'):
                reason='unit identity or verified cgroup path unavailable'
            else:
                if current is None:reason='manager identity snapshot unavailable; no extra query for diagnostics'
                elif current.get('InvocationID')!=self.invocation:
                    reason='unit no longer retained or invocation changed'
                elif current.get('ControlGroup') and Path('/sys/fs/cgroup')/current['ControlGroup'].lstrip('/')!=self.cgroup:
                    reason='manager cgroup differs from verified unit path'
            if reason is None:entry['fields']=cgroup_diagnostics(self.cgroup)
            else:entry['fields']={name:{'available':False,'value':None,'reason':reason} for name in TELEMETRY_FIELDS}
        except BaseException as exc:
            entry['fields']={name:{'available':False,'value':None,'reason':type(exc).__name__+': diagnostic read failed'} for name in TELEMETRY_FIELDS}
        if len(self.diagnostics)<64:self.diagnostics.append(entry)
        self._retain_valid(entry)
        return entry

    def _retain_valid(self,entry):
        """Keep last observed value per field, never fill a missing terminal sample."""
        try:
            for name,value in entry['fields'].items():
                if value.get('available'):
                    previous=self.last_valid.get(name)
                    if previous and previous['sampled_monotonic_ns']>entry['sampled_monotonic_ns']:continue
                    self.last_valid[name]={**value,**{k:entry[k] for k in ('phase','unit','invocation','sampled_at_utc','sampled_monotonic_ns','source','verified_cgroup_path')},'terminal_exact':False}
            if self.last_valid and self.output.is_dir():
                target=self.output/'diagnostics-last-valid.json';temp=self.output/('.diagnostics-'+uuid.uuid4().hex+'.tmp')
                with temp.open('x') as stream:
                    json.dump(self.last_valid,stream,indent=2);stream.flush();os.fsync(stream.fileno())
                temp.replace(target)
        except BaseException as exc:
            entry['persistence_error']=type(exc).__name__

    def _import_worker_snapshot(self):
        """Import one fixed worker exit sample; SIGKILL/native abort may leave none."""
        if not hasattr(self,'worker_pid') or not self.invocation:return
        try:
            fd=os.open(self.output/'worker-exit-diagnostics.json',os.O_RDONLY|os.O_NOFOLLOW)
            with os.fdopen(fd,'rb') as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):raise ValueError('WORKER_SAMPLE_NOT_REGULAR')
                raw=stream.read(131073)
            if len(raw)>131072:raise ValueError('WORKER_SAMPLE_TOO_LARGE')
            sha=hashlib.sha256(raw).hexdigest()
            if sha==self._worker_sample_hash:return
            entry=json.loads(raw)
            if (entry['unit']!=self._unit or entry['invocation']!=self.invocation or entry['pid']!=self.worker_pid or entry['verified_cgroup_path']!=str(self.cgroup) or entry['source']!='worker' or entry['phase']!='worker_exit_finally' or entry['terminal_exact'] is not False):raise ValueError('WORKER_SAMPLE_IDENTITY')
            stamp=entry['sampled_monotonic_ns']
            if type(stamp)!=int or not self.started*1e9<=stamp<=time.monotonic_ns():raise ValueError('WORKER_SAMPLE_TIME')
            if set(entry['fields'])!=set(TELEMETRY_FIELDS):raise ValueError('WORKER_SAMPLE_FIELDS')
            for value in entry['fields'].values():
                if type(value.get('available')) is not bool or (value['available'] and (not isinstance(value.get('value'),str) or value.get('reason') is not None)):raise ValueError('WORKER_SAMPLE_VALUE')
            self._worker_sample_hash=sha
            if len(self.diagnostics)<64:self.diagnostics.append(entry)
            self._retain_valid(entry)
        except FileNotFoundError:pass
        except BaseException as exc:
            self.worker_sample_error=type(exc).__name__+': '+str(exc)

    def _last_valid_receipt(self):
        now=time.monotonic_ns();result=json.loads(json.dumps(self.last_valid))
        for value in result.values():value['age_at_receipt_seconds']=max(0.,(now-value['sampled_monotonic_ns'])/1e9)
        return {'fields':result,'scope':'last observed per field, not exact terminal values; no parent fallback','worker_exit_sample_available':self._worker_sample_hash is not None,'worker_exit_sample_error':getattr(self,'worker_sample_error',None),'bounded_wait_samples':self._wait_samples,'wait_sample_cap':40,'sample_cap_reached':self._wait_samples>=40,'sampling_after_cap':'disabled; last-valid may be old on long runs'}

    def _check_record_identity(self):
        with sqlite3.connect('file:'+str(self.recorder.path)+'?mode=ro',uri=True) as db:
            row=db.execute('SELECT metadata,metadata_hash FROM runs WHERE run_id=?',(self.run_id,)).fetchone()
        if row is None or hashlib.sha256(row[0].encode()).hexdigest()!=row[1]:raise ResourceFault('T06_METADATA_INTEGRITY')
        meta=json.loads(row[0])
        if meta['run_id']!=self.run_id or meta['attempt_id']!=self.attempt_id:raise ResourceFault('T06_IDENTITY_MISMATCH')
    def _event(self,key,category,payload):
        if self.recorder is not None:
            self._check_record_identity()
            self.recorder.append(self.run_id,'resource.'+key,category,dict(run_id=self.run_id,attempt_id=self.attempt_id,**payload),producer='resource_controller')
    def _replay(self):
        if self.unit!=self._unit:raise ResourceFault('UNIT_IDENTITY_CHANGED')
        p=properties(self.unit)
        if p.get('LoadState')!='not-found' and p.get('InvocationID')!=self.invocation:raise ResourceFault('UNIT_IDENTITY_CHANGED')
        if self.recorder is not None:self._check_record_identity()
        raw=(self.output/'receipt.json').read_bytes()
        if hashlib.sha256(raw).hexdigest()!=self._receipt_hash:raise ResourceFault('RESOURCE_RECEIPT_CORRUPT')
        value=json.loads(raw)
        if value['unit']!=self._unit or value['invocation']!=self.invocation:raise ResourceFault('RESOURCE_RECEIPT_IDENTITY')
        self._event('receipt','Provenance',{'receipt':value})
        return value
    @staticmethod
    def query_receipt(output,recorder,run_id,attempt_id,seal_sha256,*,execution_scope=False):
        """Read sealed receipt after restart; never reconstruct live control rights."""
        recorder.verify(run_id,seal_sha256)
        with sqlite3.connect('file:'+str(recorder.path)+'?mode=ro',uri=True) as db:
            meta=json.loads(db.execute('SELECT metadata FROM runs WHERE run_id=?',(run_id,)).fetchone()[0])
        if meta['attempt_id']!=attempt_id:raise ResourceFault('T06_IDENTITY_MISMATCH')
        events=[];cursor=0
        while True:
            page=recorder.read(run_id,after_seq=cursor,limit=1000)
            events.extend(page['events'])
            if not page['has_more']:break
            if page['next_seq']<=cursor:raise ResourceFault('RESOURCE_CURSOR_NOT_ADVANCING')
            cursor=page['next_seq']
        # Recheck the external seal after paging as well; reject concurrent damage.
        recorder.verify(run_id,seal_sha256)
        rows=[e['payload'] for e in events if e['event_key']=='resource.receipt']
        if len(rows)!=1:raise ResourceFault('RESOURCE_RECEIPT_MISSING')
        stored=rows[0];receipt=json.loads((Path(output)/'receipt.json').read_text())
        if stored!={'run_id':run_id,'attempt_id':attempt_id,'receipt':receipt}:raise ResourceFault('RESOURCE_RECEIPT_CORRUPT')
        verified=[e['payload'] for e in events if e['event_key']=='resource.verified']
        request=[e['payload'] for e in events if e['event_key']=='resource.request']
        terminal=[e['payload'] for e in events if e['event_key']=='terminal']
        if len(verified)!=1 or len(request)!=1 or len(terminal)!=1:raise ResourceFault('RESOURCE_TRACE_INCOMPLETE')
        if verified[0]['invocation']!=receipt['invocation'] or verified[0]['unit']!=receipt['unit'] or request[0]['unit']!=receipt['unit']:raise ResourceFault('RESOURCE_RECEIPT_IDENTITY')
        outcome='interrupted' if receipt['cancel_requested'] else 'failed' if receipt['systemd'].get('Result')!='success' else 'completed'
        if execution_scope:
            execution=[e['payload'] for e in events if e['event_key']=='execution_receipt']
            if len(execution)!=1 or execution[0].get('resource')!=receipt:raise ResourceFault('RESOURCE_EXECUTION_BINDING')
            total=execution[0]
            expected='completed' if total.get('error') is None and total.get('exit_code')==0 and 'worker' in total else 'failed'
            if terminal[0]['process_outcome']!=expected or terminal[0]['cost']['wall_seconds']!=total.get('wall_seconds'):raise ResourceFault('RESOURCE_TERMINAL_MISMATCH')
        elif terminal[0]['process_outcome']!=outcome or terminal[0]['cost']['wall_seconds']!=receipt['wall_seconds']:raise ResourceFault('RESOURCE_TERMINAL_MISMATCH')
        return receipt
    def _save(self,name,value):
        path=self.output/name
        with path.open('x') as stream:json.dump(value,stream,indent=2);stream.write('\n')
    def start(self):
        if self.authorize is not None:self.authorize()
        if self.unit!=self._unit:raise ResourceFault('UNIT_IDENTITY_CHANGED')
        self.output.mkdir(parents=True,exist_ok=False);self.started=time.monotonic()
        self._save('request.json',{'unit':self.unit,'limits':self.limits,'mode':self.mode,'scientific':self.mode=='classic'})
        self._event('request','Action',{'unit':self.unit,'limits':self.limits,'mode':self.mode})
        if hasattr(self,'manifest'):
            self._save('classic-manifest.json',self.manifest)
        script=Path(__file__).with_name('resource_worker.py').resolve()
        executable=getattr(self,'python',sys.executable)
        affinity_args=[]
        if self.mode=='classic':
            count=max(1,(self.limits['cpu_percent']+99)//100);available=sorted(os.sched_getaffinity(0))
            if len(available)<count:raise ResourceFault('CPU_AFFINITY_UNAVAILABLE')
            self.expected_cpus=available[:count];affinity_args=['--property=CPUAffinity='+','.join(map(str,self.expected_cpus))]
        tasks_limit=CLASSIC_TASKS_MAX if self.mode=='classic' else 16
        args=['systemd-run','--user','--unit='+self.unit,'--property=Type=exec','--property=RemainAfterExit=yes','--property=KillMode=control-group','--property=TimeoutStopSec=1','--property=CPUAccounting=yes','--property=MemoryAccounting=yes','--property=TasksMax='+str(tasks_limit),'--property=CPUQuota='+str(self.limits['cpu_percent'])+'%','--property=MemoryMax='+str(self.limits['memory_bytes']),'--property=MemorySwapMax=0','--property=RuntimeMaxSec='+str(self.limits['wall_seconds']),'--property=StandardOutput=file:'+str(self.output/'stdout.log'),'--property=StandardError=file:'+str(self.output/'stderr.log'),'--',executable,'-I',str(script),str(self.output)]
        args[1:1]=affinity_args
        try:
            checked(args);p=properties(self.unit);self.invocation=p.get('InvocationID')
            if not self.invocation or p.get('KillMode')!='control-group':raise ResourceFault('RESOURCE_PROPERTY_MISMATCH')
            verify_duration(p.get('RuntimeMaxUSec'),self.limits['wall_seconds'])
            deadline=time.monotonic()+5
            while not (self.output/'witness.json').exists():
                if time.monotonic()>deadline or properties(self.unit).get('ActiveState') not in ('activating','active'):raise ResourceFault('WITNESS_NOT_AVAILABLE')
                time.sleep(.02)
            witness=json.loads((self.output/'witness.json').read_text());verify_kernel(witness['files'],self.limits)
            if witness['cgroup']!=p.get('ControlGroup'):raise ResourceFault('CGROUP_IDENTITY_MISMATCH')
            self.cgroup=Path('/sys/fs/cgroup')/witness['cgroup'].lstrip('/')
            parent_files={name:(self.cgroup/name).read_text().strip() for name in ('cpu.max','memory.max','memory.swap.max')}
            verify_kernel(parent_files,self.limits)
            if any(parent_files[k]!=witness['files'][k] for k in parent_files):raise ResourceFault('WITNESS_CHANGED')
            if str(witness['pid'])!=p.get('MainPID'):raise ResourceFault('PID_IDENTITY_MISMATCH')
            self.worker_pid=witness['pid']
            actual_membership=Path('/proc/'+str(witness['pid'])+'/cgroup').read_text()
            if '0::'+witness['cgroup'] not in actual_membership.splitlines():raise ResourceFault('PID_CGROUP_MISMATCH')
            if self.mode=='classic':
                if witness.get('cpu_affinity')!=self.expected_cpus or sorted(os.sched_getaffinity(witness['pid']))!=self.expected_cpus:raise ResourceFault('CPU_AFFINITY_MISMATCH')
                pids=(self.cgroup/'pids.max').read_text().strip()
                if pids!=str(tasks_limit) or p.get('TasksMax')!=str(tasks_limit):raise ResourceFault('TASKS_LIMIT_MISMATCH')
                witness['parent_pids_max']=pids
            witness['parent_readback']=parent_files
            self._save('verified.json',{'properties':p,'witness':witness,'invocation':self.invocation})
            self._event('verified','Observation',{'unit':self.unit,'invocation':self.invocation,'witness':witness,'properties':p})
            if self.authorize is not None:self.authorize()
            self._capture_diagnostics('before_release',p)
            (self.output/'release').touch(exist_ok=False)
            return self
        except BaseException as exc:
            self._cleanup_owned()
            self._save('start-failure.json',{'error':type(exc).__name__,'reason':str(exc),'wall_seconds':time.monotonic()-self.started,'invocation':self.invocation,'cleanup':self.cleanup,'execution_released':False,'resource_diagnostics':list(self.diagnostics)})
            raise
    def _cleanup_owned(self):
        self._import_worker_snapshot()
        if not self.invocation or self.unit!=self._unit:
            self.cleanup.append({'status':'not_attempted','reason':'no proven invocation identity'})
            return
        try:
            p=properties(self.unit)
            self._capture_diagnostics('before_cleanup',p)
            if p.get('LoadState')=='not-found':
                self.cleanup.append({'status':'already_absent'});return
            if p.get('InvocationID')!=self.invocation:
                self.cleanup.append({'status':'not_attempted','reason':'invocation changed'});return
            checked(['systemctl','--user','stop',self.unit]);self.stop_confirmed=True
            self.cleanup.append({'status':'stop_acknowledged'})
            # Failed units may be retained; never reset an identity not ours.
            q=properties(self.unit)
            if q.get('InvocationID')==self.invocation and q.get('ActiveState')=='failed':
                checked(['systemctl','--user','reset-failed',self.unit]);self.cleanup.append({'status':'reset_acknowledged'})
        except Exception as exc:self.cleanup.append({'status':'failed','reason':str(exc)})
    def cancel(self):
        if self.unit!=self._unit:raise ResourceFault('UNIT_IDENTITY_CHANGED')
        if self.started is None:raise ResourceFault('RESOURCE_NOT_STARTED; use query_receipt for sealed historical runs')
        if self.authorize is not None:self.authorize()
        if self._receipt is not None:return self._replay()
        if self.unit!=self._unit:raise ResourceFault('UNIT_IDENTITY_CHANGED')
        p=properties(self.unit)
        if not self.invocation or p.get('InvocationID')!=self.invocation:raise ResourceFault('UNIT_IDENTITY_CHANGED')
        self._capture_diagnostics('before_cancel',p)
        self.pre_cancel=p
        self.cancelled=True
        self._event('cancel_requested','Action',{'unit':self.unit,'invocation':self.invocation})
        self._save('cancel-request.json',{'invocation':self.invocation,'elapsed_seconds':time.monotonic()-self.started})
        try:
            checked(['systemctl','--user','stop',self.unit]);self.stop_confirmed=True
        except Exception as exc:
            self._save('cancel-failure.json',{'reason':str(exc),'error_type':type(exc).__name__,'elapsed_seconds':time.monotonic()-self.started,'resources_released':False,'cancel_requested':True,'unit':self.unit,'invocation':self.invocation,'cpu_usage_ns':None,'cpu_usage_missing_reason':'cancellation outcome unknown','resource_diagnostics':list(self.diagnostics)})
            raise
        return self.finish()
    def finish(self):
        if self.unit!=self._unit:raise ResourceFault('UNIT_IDENTITY_CHANGED')
        if self.started is None:raise ResourceFault('RESOURCE_NOT_STARTED; use query_receipt for sealed historical runs')
        if self.authorize is not None:self.authorize()
        if self._receipt is not None:return self._replay()
        if self.unit!=self._unit:raise ResourceFault('UNIT_IDENTITY_CHANGED')
        try:return self._finish()
        except BaseException as exc:
            if self._receipt is not None:raise
            self._cleanup_owned()
            self._save('finish-failure.json',{'error':type(exc).__name__,'reason':str(exc),'cleanup':self.cleanup,'resources_released':False,'resource_diagnostics':list(self.diagnostics)})
            raise
    def _finish(self):
        deadline=time.monotonic()+self.limits['wall_seconds']+5
        while True:
            p=properties(self.unit)
            if p.get('InvocationID')!=self.invocation and not (p.get('LoadState')=='not-found' and self.stop_confirmed):raise ResourceFault('UNIT_IDENTITY_CHANGED')
            eventfile=self.cgroup/'cgroup.events'
            if eventfile.exists():
                entries=dict(line.split() for line in eventfile.read_text().splitlines())
                if entries.get('populated') not in ('0','1'):raise ResourceFault('CGROUP_EVENTS_INVALID')
                populated=entries['populated']=='1'
            elif self.cgroup.exists():raise ResourceFault('CGROUP_EVENTS_MISSING')
            else:populated=False
            if not populated and p.get('MainPID','0')=='0':break
            if self._wait_samples<40 and time.monotonic()-self._last_wait_sample>=.25:
                self._capture_diagnostics('waiting_for_exit',p);self._wait_samples+=1;self._last_wait_sample=time.monotonic()
            if time.monotonic()>deadline:raise ResourceFault('RELEASE_NOT_CONFIRMED')
            time.sleep(.05)
        self._capture_diagnostics('after_process_before_cleanup',p)
        usage=p.get('CPUUsageNSec');receipt={'unit':self.unit,'invocation':self.invocation,'cancel_requested':self.cancelled,'resources_released':True,'cgroup_populated':False,'wall_seconds':time.monotonic()-self.started,'systemd':p,'cpu_usage_ns':int(usage) if usage and usage.isdigit() and int(usage)<2**64-1 else None,'cpu_usage_missing_reason':None if usage and usage.isdigit() and int(usage)<2**64-1 else 'controller no longer retained value','pre_cancel_properties':self.pre_cancel,'scientific_verification':'not_evaluated'}
        self._cleanup_owned()
        receipt['unit_cleanup']=list(self.cleanup)
        receipt['resource_diagnostics']=json.loads(json.dumps(self.diagnostics))
        receipt['resource_last_valid']=self._last_valid_receipt()
        self._save('receipt.json',receipt)
        self._receipt_hash=hashlib.sha256((self.output/'receipt.json').read_bytes()).hexdigest()
        self._receipt=receipt
        self._event('receipt','Provenance',{'receipt':receipt})
        return json.loads(json.dumps(receipt))


class ClassicResourceRun(ResourceRun):
    """Fixed worker.run inside verified cgroup, only after operator card checks."""
    def __init__(self,output,manifest,recorder,authorize):
        from .authorization import validate_manifest
        # Scientific output contains already-created T06 database; resource files
        # live in a separate child directory, while run identity stays identical.
        output=Path(output).resolve();card=validate_manifest(manifest,output)
        super().__init__(output/'resource',recorder=recorder,run_id=manifest['run_id'],attempt_id=manifest['execution']['attempt_id'],authorize=authorize)
        self.mode='classic';self.limits=dict(card['resources']);self.python=manifest['backend']['python'];self.manifest=manifest
