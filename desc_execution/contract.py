import hashlib,json,math
UPSTREAM='3c39221323e16fb19c9f843067c3a170628ad517'
def encoded(x):return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False)
def digest(x):return hashlib.sha256(encoded(x).encode()).hexdigest()
def exact(x,keys):
 if not isinstance(x,dict) or set(x)!=set(keys):raise ValueError('UNEXPECTED_FIELDS')
def real(x):
 if type(x) not in (int,float) or not math.isfinite(x):raise ValueError('FINITE_REAL_REQUIRED')
def validate(physics,plan):
 exact(physics,['format','Psi','NFP','sym','R','Z','pressure','iota'])
 if physics['format']!='desc-native-product/v1' or physics['sym'] is not True:raise ValueError('UNSUPPORTED_FORMAT')
 if type(physics['NFP'])!=int or physics['NFP']<1:raise ValueError('INVALID_NFP')
 real(physics['Psi'])
 if physics['Psi']==0:raise ValueError('ZERO_FLUX')
 for field in ('R','Z','pressure','iota'):
  rows=physics[field]
  if not isinstance(rows,list) or not rows or len(rows)>1000:raise ValueError('INVALID_MODES')
  seen=set()
  for row in rows:
   length=3 if field in ('R','Z') else 2
   if not isinstance(row,list) or len(row)!=length:raise ValueError('INVALID_ROW')
   mode=tuple(row[:-1])
   if any(type(k)!=int for k in mode) or mode in seen:raise ValueError('INVALID_MODE')
   seen.add(mode);real(row[-1])
   # DESC sign treats zero as positive; cos/cos and sin/sin are R-even,
   # exactly one sine factor is Z-odd. Never let surface construction drop
   # a nonzero coefficient incompatible with the declared symmetry.
   if field in ('R','Z') and row[-1]!=0:
    same_sign=(row[0]>=0)==(row[1]>=0)
    if same_sign!=(field=='R'):raise ValueError('STELLARATOR_SYMMETRY_CONFLICT '+field+' '+str(mode))
   if field in ('pressure','iota') and (row[0]<0 or row[0]%2):raise ValueError('EVEN_PROFILE_ONLY')
 exact(plan,['L','M','N','L_grid','M_grid','N_grid','optimizer','maxiter','ftol','xtol','gtol','wall_seconds','cpu_threads'])
 for k in ('L','M','N','L_grid','M_grid','N_grid','maxiter','cpu_threads'):
  if type(plan[k])!=int or plan[k]< (1 if k in ('maxiter','cpu_threads') else 0):raise ValueError('INVALID_PLAN_INTEGER')
 if plan['optimizer']!='lsq-exact':raise ValueError('UNSUPPORTED_OPTIMIZER')
 for k in ('ftol','xtol','gtol','wall_seconds'):
  real(plan[k])
  if plan[k]<=0:raise ValueError('INVALID_TOLERANCE_OR_BUDGET')
 if any(abs(row[0])>plan['M'] or abs(row[1])>plan['N'] for key in ('R','Z') for row in physics[key]):raise ValueError('BOUNDARY_TRUNCATION')
 return digest(physics),digest(plan)


def validate_worker_receipt(value):
 """Version-zero fixed worker receipt; optimizer outcome is not process status."""
 required={'process','optimizer_success','optimizer_message','scientific_verification','result_sha256'}
 if not isinstance(value,dict):raise ValueError('WORKER_RECEIPT_NOT_OBJECT')
 missing=required-set(value)
 if missing:raise ValueError('WORKER_RECEIPT_MISSING_FIELDS:'+','.join(sorted(missing)))
 if set(value)!=required:raise ValueError('WORKER_RECEIPT_EXTRA_FIELDS')
 if value['process']!='completed':raise ValueError('WORKER_RECEIPT_PROCESS')
 if type(value['optimizer_success']) is not bool:raise ValueError('WORKER_RECEIPT_OPTIMIZER_SUCCESS')
 if not isinstance(value['optimizer_message'],str) or not value['optimizer_message'].strip():raise ValueError('WORKER_RECEIPT_OPTIMIZER_MESSAGE')
 if value['scientific_verification']!='not_evaluated':raise ValueError('WORKER_RECEIPT_SCIENTIFIC_STATUS')
 import re
 if not isinstance(value['result_sha256'],str) or not re.fullmatch('[a-f0-9]{64}',value['result_sha256']):raise ValueError('WORKER_RECEIPT_RESULT_SHA256')
 return value
