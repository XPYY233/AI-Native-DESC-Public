"""T06-backed accepted-state stream. Trusted local worker, not a signing service."""
import hashlib,json,math,sqlite3,fcntl,os,uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote
from native_tools.trajectory import Recorder,encode,digest,validate_terminal
SOURCE='desc.optimize.least_squares.lsqtr callback after acceptance'
PRODUCER='desc_observation.stream/v1'
UPSTREAM='3c39221323e16fb19c9f843067c3a170628ad517'

def validate_event(event):
    keys={'schema','seq','kind','availability','online_vs_posthoc','observations','source','accepted_callback_index','x','x_sha256','control_allowed','unavailable'}
    if not isinstance(event,dict) or set(event)!=keys:raise ValueError('INVALID_OBSERVATION_FIELDS')
    if event['schema']!='desc-observation/v1' or event['kind']!='accepted_state_callback' or event['source']!=SOURCE or event['availability']!='online' or event['online_vs_posthoc']!='online' or event['control_allowed'] is not False:raise ValueError('OBSERVATION_SOURCE_MISMATCH')
    seq=event['seq']
    if type(seq)!=int or seq<1 or type(event['accepted_callback_index'])!=int or event['accepted_callback_index']!=seq:raise ValueError('CALLBACK_SEQUENCE')
    x=event['x']
    if not isinstance(x,list) or not x or len(x)>100000 or any(type(v) not in (int,float) or not math.isfinite(v) for v in x):raise ValueError('INVALID_VECTOR')
    raw=json.dumps(x,separators=(',',':'),allow_nan=False)
    if hashlib.sha256(raw.encode()).hexdigest()!=event['x_sha256']:raise ValueError('VECTOR_HASH_MISMATCH')
    if event['observations']!={'accepted_state_only':True} or not isinstance(event['unavailable'],dict) or not {'rejected_trials','cost','trust_radius','iteration'}<=event['unavailable'].keys() or any(not isinstance(v,str) or not v for v in event['unavailable'].values()):raise ValueError('INVALID_OBSERVATION_SCOPE')
    return event

def _load(database,run_id,attempt_id,*,include_all=False,include_logs=False):
    path=Path(database).absolute()
    db=sqlite3.connect('file:'+quote(str(path),safe='/')+'?mode=ro',uri=True)
    try:
        db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
        row=db.execute('SELECT metadata,metadata_hash,seal FROM runs WHERE run_id=?',(run_id,)).fetchone()
        if row is None:raise ValueError('RUN_NOT_FOUND')
        if digest(row[0].encode())!=row[1]:raise ValueError('METADATA_CORRUPT')
        meta=json.loads(row[0])
        if meta['run_id']!=run_id or meta['attempt_id']!=attempt_id or meta['upstream_sha']!=UPSTREAM:raise ValueError('STREAM_IDENTITY_MISMATCH')
        events=[];vectors=[];receipts=[];all_events=[];epoch=None
        rows=db.execute('SELECT seq,event_key,fingerprint,body,log FROM events WHERE run_id=? ORDER BY seq',(run_id,)).fetchall()
        for expected,(seq,key,fp,body,log) in enumerate(rows,1):
            e=json.loads(body)
            if seq!=expected or e['seq']!=seq or e['event_key']!=key or e['run_id']!=run_id or e['attempt_id']!=attempt_id or e['task_id']!=meta['task_id'] or e['provenance_sha256']!=row[1]:raise ValueError('EVENT_IDENTITY_OR_SEQUENCE')
            request={k:e[k] for k in ('category','payload','producer','log_sha256')}
            if digest(encode(request).encode())!=fp or e['log_sha256']!=(None if log is None else digest(log)):raise ValueError('EVENT_INTEGRITY')
            all_events.append(e)
            if key.startswith('observer.'):
                if e['producer']!=PRODUCER:raise ValueError('PRODUCER_MISMATCH')
                payload=e['payload']
                event_epoch=payload.get('producer_epoch')
                # Legacy unbound streams remain readable, never resumable.
                if event_epoch is not None and (not isinstance(event_epoch,str) or len(event_epoch)!=32 or any(c not in '0123456789abcdef' for c in event_epoch)):raise ValueError('INVALID_PRODUCER_EPOCH')
                if events and event_epoch!=epoch:raise ValueError('PRODUCER_EPOCH_MISMATCH')
                epoch=event_epoch
                if payload.get('run_id')!=run_id or payload.get('attempt_id')!=attempt_id:raise ValueError('STREAM_IDENTITY_MISMATCH')
                if key.startswith('observer.accepted.'):
                    if receipts:raise ValueError('EVENT_AFTER_OBSERVATION_CLOSE')
                    v=validate_event(payload['observation'])
                    if key!='observer.accepted.'+str(v['seq']) or e['category']!='Observation':raise ValueError('CALLBACK_SEQUENCE')
                    if vectors and (v['seq']<=vectors[-1]['seq'] or len(v['x'])!=len(vectors[-1]['x'])):raise ValueError('CALLBACK_SEQUENCE_OR_LAYOUT')
                    vectors.append(v)
                elif key=='observer.receipt':
                    if receipts or e['category']!='Provenance':raise ValueError('RECEIPT_DUPLICATE')
                    _validate_receipt(payload['receipt'],vectors);receipts.append(payload['receipt'])
                else:raise ValueError('UNKNOWN_STREAM_EVENT')
                events.append(e)
        if row[2] is not None:
            terminal=[json.loads(b) for a,k,f,b,l in rows if k=='terminal']
            if len(terminal)!=1 or terminal[0]['category']!='Outcome' or terminal[0]['seq']!=len(rows):raise ValueError('SEALED_TERMINAL_INVALID')
            validate_terminal(terminal[0]['payload'])
            manifest={'schema':'seal/v0.1','metadata_sha256':row[1],'events':[{'seq':a,'event_sha256':digest(b.encode()),'log_sha256':None if l is None else digest(l)} for a,k,f,b,l in rows],'scientific_signature':None}
            if encode(manifest)!=row[2]:raise ValueError('SEAL_MISMATCH')
        snapshot=(meta,events,vectors,receipts,row[2] is not None)
        if include_logs:return snapshot,all_events,{seq:log for seq,key,fp,body,log in rows}
        return (snapshot,all_events) if include_all else snapshot
    finally:db.close()

def _validate_receipt(r,vectors):
    if not isinstance(r,dict) or set(r)!={'enabled','callback_calls','emitted','dropped','errors','complete','scientific_acceptance'}:raise ValueError('INVALID_RECEIPT')
    if any(type(r[k])!=int or r[k]<0 for k in ('callback_calls','emitted','dropped')) or type(r['enabled'])!=bool or type(r['complete'])!=bool or not isinstance(r['errors'],list) or r['scientific_acceptance']!='not_evaluated':raise ValueError('INVALID_RECEIPT')
    if r['emitted']!=len(vectors) or r['callback_calls']<r['emitted']+r['dropped'] or (vectors and vectors[-1]['seq']>r['callback_calls']):raise ValueError('RECEIPT_COUNT_MISMATCH')
    failed=r['callback_calls']-r['emitted']-r['dropped']
    if r['callback_calls']>1000000:raise ValueError('RECEIPT_TOO_LARGE')
    if len(r['errors'])!=min(failed,10):raise ValueError('RECEIPT_ERROR_COUNT')
    emitted={v['seq'] for v in vectors};seen=set()
    for e in r['errors']:
        if not isinstance(e,dict) or e.get('kind')!='diagnostic_error' or e.get('source')!='readonly_observer' or e.get('online_vs_posthoc')!='online' or type(e.get('seq'))!=int or not 1<=e['seq']<=r['callback_calls'] or e['seq'] in emitted or e['seq'] in seen or e.get('callback_index')!=e['seq'] or not isinstance(e.get('type'),str):raise ValueError('RECEIPT_ERROR_LOCATION')
        seen.add(e['seq'])
    missing=[i for i in range(1,r['callback_calls']-r['dropped']+1) if i not in emitted]
    if any(i>r['callback_calls']-r['dropped'] for i in emitted) or sorted(seen)!=missing[:10]:raise ValueError('RECEIPT_GAPS_MISMATCH')
    if not r['enabled'] and r['callback_calls']!=0:raise ValueError('DISABLED_RECEIPT')
    if r['complete']!=(failed==0 and r['dropped']==0):raise ValueError('FALSE_COMPLETE')

@contextmanager
def _writer_lock(path):
    # Serialize stream validation+append across local writer instances/processes.
    # T06 still owns the SQLite transaction; readers remain lock-free/read-only.
    with open(path,'rb') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX)
        try:yield
        finally:fcntl.flock(handle,fcntl.LOCK_UN)


class TrajectorySink:
    """Attach to an existing T06 run. Never creates run or scientific terminal.

    One producer lifetime per T06 run/attempt; epoch is bound on first append.
    T06 stores one immutable attempt per run: restart requires a new run_id AND
    attempt_id, never a second producer on the same record. Do not resume after
    restart; record final receipt before Recorder.finish/seal. Source fields are
    validated, not cryptographic proof against the trusted Python worker itself.
    """
    def __init__(self,database,run_id,attempt_id):
        self.database=Path(database);self.run_id=run_id;self.attempt_id=attempt_id
        self.epoch=uuid.uuid4().hex;self.pid=os.getpid()
        with _writer_lock(self.database):
            _,events,_,_,sealed=_load(database,run_id,attempt_id)
            if events or sealed:raise ValueError('PRODUCER_LIFETIME_ALREADY_BOUND')
        self.recorder=Recorder(database)
    def _check_owner(self,events):
        if os.getpid()!=self.pid:raise ValueError('PRODUCER_PROCESS_CHANGED')
        if events and events[0]['payload'].get('producer_epoch')!=self.epoch:raise ValueError('PRODUCER_LIFETIME_ALREADY_BOUND')
    def __call__(self,raw):
        with _writer_lock(self.database):return self._append(raw)
    def _append(self,raw):
        if not isinstance(raw,str) or len(raw)>8*1024*1024:raise ValueError('INVALID_EVENT_BYTES')
        v=validate_event(json.loads(raw));meta,events,vectors,receipts,sealed=_load(self.database,self.run_id,self.attempt_id)
        self._check_owner(events)
        if receipts or sealed:raise ValueError('OBSERVATION_CLOSED')
        if vectors and (v['seq']<=vectors[-1]['seq'] or len(v['x'])!=len(vectors[-1]['x'])):raise ValueError('CALLBACK_SEQUENCE_OR_LAYOUT')
        payload={'run_id':self.run_id,'attempt_id':self.attempt_id,'producer_epoch':self.epoch,'observation':v}
        self.recorder.append(self.run_id,'observer.accepted.'+str(v['seq']),'Observation',payload,producer=PRODUCER)
    def close(self,receipt):
        with _writer_lock(self.database):return self._close(receipt)
    def _close(self,receipt):
        _,events,vectors,receipts,sealed=_load(self.database,self.run_id,self.attempt_id)
        self._check_owner(events)
        _validate_receipt(receipt,vectors)
        if receipts:
            if receipts[0]!=receipt:raise ValueError('RECEIPT_CONFLICT')
            return
        if sealed:raise ValueError('OBSERVATION_CLOSED')
        self.recorder.append(self.run_id,'observer.receipt','Provenance',{'run_id':self.run_id,'attempt_id':self.attempt_id,'producer_epoch':self.epoch,'receipt':receipt},producer=PRODUCER)

def inspect_stream(database,run_id,attempt_id,after_seq=0,limit=100):
    if type(after_seq)!=int or after_seq<0 or type(limit)!=int or not 1<=limit<=1000:raise ValueError('INVALID_CURSOR')
    return _status(_load(database,run_id,attempt_id),run_id,attempt_id,after_seq,limit)

def _status(snapshot,run_id,attempt_id,after_seq=0,limit=100):
    meta,events,vectors,receipts,sealed=snapshot
    selected=[e for e in events if e['seq']>after_seq]
    page=selected[:limit]
    receipt=receipts[0] if receipts else None
    present={v['seq'] for v in vectors}
    missing=None if receipt is None else [i for i in range(1,receipt['callback_calls']+1) if i not in present]
    return {'run_id':run_id,'attempt_id':attempt_id,'partition':meta['partition'],'task_id':meta['task_id'],'events':page,'next_seq':page[-1]['seq'] if page else after_seq,'has_more':len(selected)>limit,'delivered':len(vectors),'missing_callback_indices':missing,'receipt':receipt,'observation_status':'open_or_interrupted' if receipt is None else ('disabled' if not receipt['enabled'] else 'complete' if receipt['complete'] else 'incomplete'),'sealed':sealed,'integrity_scope':'stored seal checked; external trusted seal required against complete rewrite' if sealed else 'current snapshot hashes checked; unsealed suffix deletion cannot be excluded','cursor_scope':'global T06 sequence; page contains observation namespace only','scientific_acceptance':'not_evaluated'}

def event_table(database,run_id,attempt_id):
    return _table(_load(database,run_id,attempt_id)[2])

def _table(vectors):
    rows=[];previous=None;last_seq=0
    for v in vectors:
        change=None
        if previous is not None and v['seq']==last_seq+1:
            change=math.dist(v['x'],previous)
            if not math.isfinite(change):raise ValueError('NONFINITE_CHANGE_NORM')
        rows.append({'callback_index':v['seq'],'x_sha256':v['x_sha256'],'accepted_state_change_norm':change,'gap_before':v['seq']!=last_seq+1})
        previous=v['x'];last_seq=v['seq']
    return rows


def stream_snapshot(database,run_id,attempt_id):
    """Status and table derived from ONE SQLite read transaction."""
    snapshot=_load(database,run_id,attempt_id)
    return _status(snapshot,run_id,attempt_id),_table(snapshot[2])
