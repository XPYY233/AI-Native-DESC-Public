"""Trusted local single-account service. Authorization config is operator-owned.

Never accepts an authorization flag, shell command or solver request. SQLite
commits the dispatch intent as unknown BEFORE launching a fixed child process.
An interrupted attempt is never automatically retried: exactly-once external
effects cannot be guaranteed by the database transaction.
"""
import base64
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
FIXTURES={"echo-ok":0,"echo-fail":3}

def encoded(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False)

def digest(value):return hashlib.sha256(encoded(value).encode()).hexdigest()
def now():return datetime.now(timezone.utc).isoformat()
def ident(value):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}",value):raise Fault("INVALID_ID")
    return value

class Fault(ValueError):pass

class Service:
    def __init__(self, database, policy):
        self.database=Path(database).absolute()
        self.policy=Path(policy).absolute()
        self._policy() # Fail closed before database creation.
        self.database.parent.mkdir(parents=True,exist_ok=True)
        with self._db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS objects(id TEXT PRIMARY KEY, kind TEXT NOT NULL, body TEXT NOT NULL, sha TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS immutable_update BEFORE UPDATE ON objects BEGIN SELECT RAISE(ABORT,'IMMUTABLE'); END;
            CREATE TRIGGER IF NOT EXISTS immutable_delete BEFORE DELETE ON objects BEGIN SELECT RAISE(ABORT,'IMMUTABLE'); END;
            CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, request_sha TEXT NOT NULL,
              physics_id TEXT NOT NULL, plan_id TEXT NOT NULL, gate_id TEXT NOT NULL, fixture TEXT NOT NULL,
              state TEXT NOT NULL, dispatches INTEGER NOT NULL DEFAULT 0, result TEXT);
            CREATE TABLE IF NOT EXISTS run_snapshots(run_id TEXT PRIMARY KEY, body TEXT NOT NULL, sha TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS immutable_snapshot_update BEFORE UPDATE ON run_snapshots BEGIN SELECT RAISE(ABORT,'IMMUTABLE_SNAPSHOT'); END;
            CREATE TRIGGER IF NOT EXISTS immutable_snapshot_delete BEFORE DELETE ON run_snapshots BEGIN SELECT RAISE(ABORT,'IMMUTABLE_SNAPSHOT'); END;
            CREATE TABLE IF NOT EXISTS events(run_id TEXT NOT NULL, seq INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(run_id,seq));
            """)

    @contextmanager
    def _db(self):
        db=sqlite3.connect(self.database,timeout=30)
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback();raise
        finally:db.close()

    def _policy(self,action=None):
        # Same-uid operator model, NOT protection against a malicious OS owner.
        fd=os.open(self.policy,os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd) as f:
            info=os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077:
                raise Fault("UNSAFE_POLICY_PERMISSIONS")
            p=json.load(f)
        if set(p)!={"version","enabled","allow_write","allow_submit","allow_execute","max_runs","allowed_fixtures","allowed_gate_sha256"} or p['version']!=1:
            raise Fault("INVALID_POLICY")
        if any(type(p[k]) is not bool for k in ('enabled','allow_write','allow_submit','allow_execute')):raise Fault('INVALID_POLICY')
        if type(p['max_runs']) is not int or p['max_runs']<0:raise Fault('INVALID_POLICY')
        if not isinstance(p['allowed_fixtures'],list) or any(x not in FIXTURES for x in p['allowed_fixtures']):raise Fault('INVALID_POLICY')
        if not isinstance(p['allowed_gate_sha256'],list) or any(not isinstance(x,str) or not re.fullmatch('[a-f0-9]{64}',x) for x in p['allowed_gate_sha256']):raise Fault('INVALID_POLICY')
        if not p['enabled'] or (action and not p['allow_'+action]):raise Fault("NOT_AUTHORIZED")
        return p

    def _object(self,db,object_id,kind):
        row=db.execute('SELECT * FROM objects WHERE id=?',(ident(object_id),)).fetchone()
        if row is None or row['kind']!=kind:raise Fault('NOT_FOUND_OR_WRONG_KIND')
        value=json.loads(row['body'])
        if digest(value)!=row['sha']:raise Fault('OBJECT_INTEGRITY')
        return value,row['sha']

    def _run(self,db,run_id):
        row=db.execute('SELECT * FROM runs WHERE id=?',(ident(run_id),)).fetchone()
        if row is None:raise Fault('NOT_FOUND')
        snapshot=db.execute('SELECT body,sha FROM run_snapshots WHERE run_id=?',(run_id,)).fetchone()
        if snapshot is None:raise Fault('RUN_SNAPSHOT_MISSING')
        saved=json.loads(snapshot['body'])
        if digest(saved)!=snapshot['sha']:raise Fault('RUN_SNAPSHOT_INTEGRITY')
        request={'task_id':row['physics_id'],'plan_id':row['plan_id'],'gate_id':row['gate_id'],'request_id':row['request_id'],'fixture':row['fixture']}
        if request!=saved['request'] or row['request_sha']!=snapshot['sha']:raise Fault('RUN_INTEGRITY')
        physical,ph=self._object(db,row['physics_id'],'physics')
        plan,pl=self._object(db,row['plan_id'],'plan')
        gate,ga=self._object(db,row['gate_id'],'gate')
        if saved!={'request':request,'physics':ph,'plan':pl,'gate':ga}:raise Fault('RUN_INTEGRITY')
        events=[json.loads(e[0]) for e in db.execute('SELECT body FROM events WHERE run_id=? ORDER BY seq',(run_id,))]
        if not events or events[0]['kind']!='submitted' or events[0]['payload']['request_sha256']!=row['request_sha']:raise Fault('RUN_EVENT_INTEGRITY')
        if any(e['seq']!=i+1 or e['run_id']!=run_id for i,e in enumerate(events)):raise Fault('RUN_EVENT_INTEGRITY')
        dispatches=sum(e['kind']=='dispatch_intent' for e in events)
        finishes=[e for e in events if e['kind']=='finished']
        state=row['state']
        if row['dispatches']!=dispatches or dispatches not in (0,1):raise Fault('RUN_STATE_INTEGRITY')
        if state=='queued':
            valid=dispatches==0 and not finishes and row['result'] is None and len(events)==1
        elif state=='unknown':valid=dispatches==1 and not finishes and row['result'] is None
        elif state in ('completed','failed'):
            valid=dispatches==1 and len(finishes)==1 and row['result']==encoded(finishes[0]['payload']) and finishes[0]==events[-1]
            if valid:valid=(state=='completed')==(finishes[0]['payload']['exit_code']==0)
        else:valid=False
        if not valid:raise Fault('RUN_STATE_INTEGRITY')
        return row

    def put(self,object_id,kind,body):
        ident(object_id)
        if kind not in ('physics','plan','gate') or not isinstance(body,dict):raise Fault('INVALID_OBJECT')
        if kind=='physics':
            if set(body)!={'source_kind','spec'} or body['source_kind'] not in ('physical-input','historical-result') or not isinstance(body['spec'],dict) or not body['spec']:
                raise Fault('INVALID_PHYSICS_REFERENCE')
        elif kind=='gate':
            if set(body)!={'protocol_id','protocol_sha256'} or not isinstance(body['protocol_sha256'],str) or not re.fullmatch('[a-f0-9]{64}',body['protocol_sha256']):raise Fault('INVALID_GATE_REFERENCE')
            ident(body['protocol_id'])
        else:
            if set(body)!={'task_id','configuration'}:raise Fault('INVALID_PLAN')
            from importlib.resources import files
            schema=json.loads(files('task_service').joinpath('configure_solver.json').read_text())['inputSchema']
            from jsonschema import Draft202012Validator
            try:Draft202012Validator(schema).validate(body)
            except Exception as exc:raise Fault('INVALID_PLAN') from exc
            # Checkpoint semantics cannot yet be honored by this executor.
            if body['configuration']['initialization']!={'kind':'boundary-only','source_id':None}:raise Fault('UNSUPPORTED_INITIALIZATION')
        with self._db() as db:
            policy=self._policy('write')
            if kind=='plan':
                physical,_=self._object(db,body['task_id'],'physics')
                if physical['source_kind']!='physical-input':raise Fault('HISTORY_VIEW_ONLY')
            if kind=='gate' and body['protocol_sha256'] not in policy['allowed_gate_sha256']:raise Fault('GATE_NOT_AUTHORIZED')
            return self._put_immutable(db,object_id,kind,body)

    def _put_immutable(self,db,object_id,kind,body):
        raw=encoded(body);sha=digest(body)
        old=db.execute('SELECT kind,body FROM objects WHERE id=?',(object_id,)).fetchone()
        if old:
            if old['kind']!=kind or old['body']!=raw:raise Fault('OBJECT_CONFLICT')
        else:
            db.execute('INSERT INTO objects VALUES (?,?,?,?)',(object_id,kind,raw,sha))
        return {'id':object_id,'sha256':sha}

    def inspect_object(self,object_id,kind):
        self._policy()
        with self._db() as db:
            body,sha=self._object(db,object_id,kind)
            return {'id':object_id,'kind':kind,'sha256':sha,'body':body}

    def _event(self,db,run_id,kind,payload):
        seq=db.execute('SELECT COALESCE(MAX(seq),0)+1 FROM events WHERE run_id=?',(run_id,)).fetchone()[0]
        db.execute('INSERT INTO events VALUES (?,?,?)',(run_id,seq,encoded({'run_id':run_id,'seq':seq,'time':now(),'kind':kind,'payload':payload})))

    def submit(self,request):
        if not isinstance(request,dict) or set(request)!={'task_id','plan_id','gate_id','request_id','fixture'}:raise Fault('INVALID_REQUEST')
        for k in request:ident(request[k])
        if request['fixture'] not in FIXTURES:raise Fault('UNSUPPORTED_EXECUTOR')
        with self._db() as db:
            policy=self._policy('submit') # Must run even for duplicate/replayed requests.
            physical,ph=self._object(db,request['task_id'],'physics')
            plan,pl=self._object(db,request['plan_id'],'plan')
            gate,ga=self._object(db,request['gate_id'],'gate')
            if physical['source_kind']!='physical-input':raise Fault('HISTORY_VIEW_ONLY')
            if plan['task_id']!=request['task_id']:raise Fault('PLAN_TASK_MISMATCH')
            if gate['protocol_sha256'] not in policy['allowed_gate_sha256'] or request['fixture'] not in policy['allowed_fixtures']:raise Fault('NOT_AUTHORIZED')
            sha=digest({'request':request,'physics':ph,'plan':pl,'gate':ga})
            old=db.execute('SELECT * FROM runs WHERE request_id=?',(request['request_id'],)).fetchone()
            if old:
                if old['request_sha']!=sha:raise Fault('REQUEST_CONFLICT')
                return dict(self._run(db,old['id']))
            if db.execute('SELECT COUNT(*) FROM runs').fetchone()[0]>=policy['max_runs']:raise Fault('RUN_QUOTA_EXCEEDED')
            run_id='run-'+uuid.uuid4().hex
            db.execute('INSERT INTO runs(id,request_id,request_sha,physics_id,plan_id,gate_id,fixture,state) VALUES (?,?,?,?,?,?,?,?)',
                (run_id,request['request_id'],sha,request['task_id'],request['plan_id'],request['gate_id'],request['fixture'],'queued'))
            snapshot={'request':request,'physics':ph,'plan':pl,'gate':ga}
            db.execute('INSERT INTO run_snapshots VALUES (?,?,?)',(run_id,encoded(snapshot),sha))
            self._event(db,run_id,'submitted',{'request_sha256':sha,'physics_sha256':ph,'plan_sha256':pl,'gate_sha256':ga,'scientific_verification':'not_evaluated'})
            return dict(db.execute('SELECT * FROM runs WHERE id=?',(run_id,)).fetchone())

    def get(self,run_id):
        self._policy()
        with self._db() as db:
            return dict(self._run(db,run_id))

    def events(self,run_id,after=0,limit=100):
        if type(after) is not int or after<0 or type(limit) is not int or not 1<=limit<=1000:raise Fault('INVALID_CURSOR')
        self.get(run_id)
        with self._db() as db:
            rows=db.execute('SELECT body FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?',(run_id,after,limit+1)).fetchall()
            events=[json.loads(row[0]) for row in rows[:limit]]
            return {'events':events,'next_seq':events[-1]['seq'] if events else after,'has_more':len(rows)>limit}

    def execute(self,run_id):
        with self._db() as db:
            policy=self._policy('execute')
            row=self._run(db,run_id)
            physical,_=self._object(db,row['physics_id'],'physics')
            plan,_=self._object(db,row['plan_id'],'plan')
            if physical['source_kind']!='physical-input' or plan['task_id']!=row['physics_id']:raise Fault('RUN_REFERENCE_MISMATCH')
            gate,_=self._object(db,row['gate_id'],'gate')
            if row['fixture'] not in policy['allowed_fixtures'] or gate['protocol_sha256'] not in policy['allowed_gate_sha256']:raise Fault('NOT_AUTHORIZED')
            if row['state']!='queued':return dict(row)
            # Unknown is committed BEFORE the external effect. No retry can dispatch again.
            db.execute("UPDATE runs SET state='unknown',dispatches=dispatches+1 WHERE id=?",(run_id,))
            self._event(db,run_id,'dispatch_intent',{'state':'unknown','reason':'external completion not yet durably observed'})
        start=time.monotonic()
        worker=Path(__file__).with_name('worker.py')
        try:
            result=subprocess.run([sys.executable,'-I',str(worker),row['fixture']],capture_output=True,timeout=5,env={'PATH':'/usr/bin:/bin'})
            expected=(0,b'engineering fixture completed\n',b'') if row['fixture']=='echo-ok' else (3,b'',b'engineering fixture failed\n')
            if (result.returncode,result.stdout,result.stderr)!=expected:
                return self._unknown_receipt(run_id,'unexpected_receipt',start,result.stdout,result.stderr,result.returncode,
                    'fixture_mismatch','fixed fixture response mismatch; operator reconciliation required')
            payload={'exit_code':result.returncode,'stdout':result.stdout.decode('utf-8'),'stderr':result.stderr.decode('utf-8'),
                'wall_seconds':time.monotonic()-start,'scientific_verification':'not_evaluated'}
        except subprocess.TimeoutExpired as exc:
            return self._unknown_receipt(run_id,'execution_error',start,exc.stdout,exc.stderr,None,'TimeoutExpired',str(exc))
        except OSError as exc:
            return self._unknown_receipt(run_id,'execution_error',start,None,None,None,type(exc).__name__,str(exc))
        return self._finish(run_id,payload)

    def _unknown_receipt(self,run_id,kind,start,stdout,stderr,exit_code,error_kind,message):
        def stream(value):
            if value is None:return {'available':False,'reason':'not captured','base64':None}
            if isinstance(value,str):value=value.encode('utf-8')
            return {'available':True,'base64':base64.b64encode(value).decode('ascii'),'sha256':hashlib.sha256(value).hexdigest(),'bytes':len(value)}
        payload={'stdout':stream(stdout),'stderr':stream(stderr),'exit_code':exit_code,
                 'wall_seconds':time.monotonic()-start,'error_kind':error_kind,'message':message,
                 'reconciliation_required':True,'scientific_verification':'not_evaluated'}
        with self._db() as db:
            self._run(db,run_id)
            self._event(db,run_id,kind,payload)
            return dict(self._run(db,run_id))

    def _finish(self,run_id,payload):
        with self._db() as db:
            # Completion must be retained even if later authorization is revoked.
            row=self._run(db,run_id)
            if row['state']!='unknown':raise Fault('INVALID_COMPLETION_STATE')
            db.execute('UPDATE runs SET state=?,result=? WHERE id=?',('completed' if payload['exit_code']==0 else 'failed',encoded(payload),run_id))
            self._event(db,run_id,'finished',payload)
            return dict(db.execute('SELECT * FROM runs WHERE id=?',(run_id,)).fetchone())
