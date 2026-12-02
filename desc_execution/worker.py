"""Fixed native-product constructor. Invoked only after operator authorization.
No input files, arbitrary options, saved equilibrium or executable code accepted.
"""
import sys,json,hashlib,re,subprocess
from pathlib import Path

def run(manifest,output):
 """Internal unapproved constructor seam for synthetic tests; NOT an authorized entry.

 Direct Python callers are trusted developer code, outside dispatch permissions.
 Production CLI and service remain fail-closed pending resource/run-card review.
 """
 from desc_execution.contract import validate,UPSTREAM
 p=manifest['physics'];s=manifest['plan'];validate(p,s)
 source=Path(manifest['backend']['source']).resolve();sys.path.insert(0,str(source))
 import desc
 if not Path(desc.__file__).resolve().is_relative_to(source):raise ValueError('BACKEND_IDENTITY')
 version=desc.__version__
 if not isinstance(version,str) or not re.fullmatch(r'0\.17\.4(?:\+\d+\.g[0-9a-f]+)?',version):raise ValueError('BACKEND_VERSION')
 # Derived labels are allowed only when the operator-bound build is clean and exact.
 build=manifest.get('backend_build')
 if 'run_id' in manifest and build is None:raise ValueError('BACKEND_BUILD_REQUIRED')
 if '+' in version or build is not None:
  if not isinstance(build,dict) or set(build)!={'source_commit'} or not re.fullmatch('[0-9a-f]{40}',build['source_commit']):raise ValueError('BACKEND_BUILD_REQUIRED')
  head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=source,text=True).strip()
  if head!=build['source_commit'] or subprocess.check_output(['git','status','--porcelain'],cwd=source,text=True).strip():raise ValueError('BACKEND_BUILD_MISMATCH')
 from desc.equilibrium import Equilibrium
 from desc.geometry import FourierRZToroidalSurface
 from desc.profiles import PowerSeriesProfile
 surface=FourierRZToroidalSurface(R_lmn=[x[2] for x in p['R']],Z_lmn=[x[2] for x in p['Z']],modes_R=[x[:2] for x in p['R']],modes_Z=[x[:2] for x in p['Z']],NFP=p['NFP'],sym=True,check_orientation=False)
 eq=Equilibrium(Psi=p['Psi'],NFP=p['NFP'],sym=True,surface=surface,pressure=PowerSeriesProfile([x[1] for x in p['pressure']],modes=[x[0] for x in p['pressure']]),iota=PowerSeriesProfile([x[1] for x in p['iota']],modes=[x[0] for x in p['iota']]),check_orientation=False,**{k:s[k] for k in ('L','M','N','L_grid','M_grid','N_grid')})
 from desc_observation.worker_bridge import prepare,close
 observer,sink=prepare(manifest,output)
 print('DESC worker: boundary cold start; beginning solve',flush=True)
 solve_failed=True
 try:
  options={} if observer is None else {'readonly_observer':observer}
  eq,result=eq.solve(optimizer=s['optimizer'],maxiter=s['maxiter'],ftol=s['ftol'],xtol=s['xtol'],gtol=s['gtol'],verbose=3,**({'options':options} if observer is not None else {}))
  if observer is not None and result.get('observation_receipt')!=observer.receipt():raise ValueError('OBSERVATION_RECEIPT_NOT_RETURNED')
  solve_failed=False
 finally:
  close(observer,sink,output,solve_failed)
 target=Path(output)/'result.h5';eq.save(str(target))
 receipt={'process':'completed','optimizer_success':bool(result['success']),'optimizer_message':str(result['message']),'scientific_verification':'not_evaluated','result_sha256':hashlib.sha256(target.read_bytes()).hexdigest()}
 (Path(output)/'receipt.json').write_text(json.dumps(receipt,allow_nan=False))

if __name__=='__main__':
 raise SystemExit('RESOURCE_ENFORCEMENT_NOT_IMPLEMENTED: real run card not authorized')
