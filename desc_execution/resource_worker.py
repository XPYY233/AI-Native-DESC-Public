"""Fixed handshake worker; invokes fixed DESC only after run-card/resource checks."""
import json,os,sys,time,subprocess
from pathlib import Path
from importlib.machinery import PathFinder


class WorkerPackages:
    """Use the approved project code, while dependencies come from the solver venv."""
    @staticmethod
    def find_spec(fullname, path=None, target=None):
        if fullname in {"desc_execution", "desc_observation", "native_tools", "task_service"}:
            return PathFinder.find_spec(fullname, [str(Path(__file__).resolve().parents[1])])
        return None

def _main():
    root=Path(sys.argv[1]);request=json.loads((root/'request.json').read_text())
    cg=next(line.split(':',2)[2] for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::'))
    path=Path('/sys/fs/cgroup')/cg.lstrip('/')
    witness={'cpu_affinity':sorted(os.sched_getaffinity(0)),'pid':os.getpid(),'cgroup':cg,'files':{name:(path/name).read_text().strip() for name in ('cpu.max','memory.max','memory.swap.max','pids.max','cgroup.events')}}
    temp=root/'witness.tmp';temp.write_text(json.dumps(witness));temp.replace(root/'witness.json')
    deadline=time.monotonic()+5
    while not (root/'release').exists():
        if time.monotonic()>deadline:raise SystemExit(4)
        time.sleep(.01)
    mode=request['mode']
    if mode=='classic':
        from desc_execution.authorization import validate_manifest,verify_dispatch_snapshot
        from desc_execution.resources import verify_kernel
        manifest=json.loads((root/'classic-manifest.json').read_text());output=root.parent
        card=validate_manifest(manifest,output)
        verify_dispatch_snapshot(manifest)
        if request['limits']!=card['resources']:raise ValueError('RESOURCE_CARD_MISMATCH')
        verify_kernel({name:(path/name).read_text().strip() for name in ('cpu.max','memory.max','memory.swap.max')},card['resources'])
        if len(os.sched_getaffinity(0))!=max(1,(card['resources']['cpu_percent']+99)//100):raise ValueError('CPU_AFFINITY_MISMATCH')
        # The fixed module is not selected from client input. No shell or plugin.
        os.environ.update(JAX_PLATFORMS='cpu',JAX_ENABLE_X64='true',OMP_NUM_THREADS=str(manifest['plan']['cpu_threads']),OPENBLAS_NUM_THREADS=str(manifest['plan']['cpu_threads']))
        from desc_execution.worker import run
        run(manifest,output)
        return
    if mode=='complete':
        payload=bytearray(1024*1024);print(json.dumps({'bytes':len(payload),'result':'bounded-engineering-only'}),flush=True)
        return
    if mode not in ('hold','timeout'):raise SystemExit(5)
    child=subprocess.Popen(['/usr/bin/sleep','20'])
    (root/'child.json').write_text(json.dumps({'pid':child.pid}))
    time.sleep(20)
def main():
    sys.meta_path.insert(0, WorkerPackages())
    try:return _main()
    finally:
        # One bounded exit snapshot, no waiting and no change to the exit signal.
        # SIGKILL/native abort cannot execute this; parent retains earlier samples.
        try:
            from desc_execution.resources import cgroup_diagnostics
            from datetime import datetime,timezone
            root=Path(sys.argv[1]);request=json.loads((root/'request.json').read_text())
            cg=next(line.split(':',2)[2] for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::'))
            sample={'unit':request['unit'],'invocation':os.environ.get('INVOCATION_ID'),'pid':os.getpid(),'verified_cgroup_path':str(Path('/sys/fs/cgroup')/cg.lstrip('/')),'source':'worker','phase':'worker_exit_finally','terminal_exact':False,'sampled_at_utc':datetime.now(timezone.utc).isoformat(),'sampled_monotonic_ns':time.monotonic_ns(),'fields':cgroup_diagnostics(Path('/sys/fs/cgroup')/cg.lstrip('/'))}
            temp=root/'worker-exit-diagnostics.tmp'
            with temp.open('x') as stream:
                json.dump(sample,stream,indent=2);stream.flush();os.fsync(stream.fileno())
            temp.replace(root/'worker-exit-diagnostics.json')
        except BaseException:pass # Diagnostic failure must never mask execution failure.

if __name__=='__main__':main()
