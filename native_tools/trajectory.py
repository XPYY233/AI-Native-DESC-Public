"""T06 local trusted-user recorder. No solver, scheduler or scientific signer.

SQLite transactions atomically retain events and exact log bytes. The database
is authoritative; the recovery index is derived, never a fabricated outcome.
"""
import hashlib
import json
import math
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

CATEGORIES = {"Task", "State", "Observation", "Action", "Transition", "Outcome",
              "Cost", "Verification", "Provenance"}
REQUIRED = {"task_id", "run_id", "attempt_id", "project_sha", "upstream_sha",
            "physics_sha256", "gate_sha256", "environment", "plan", "units",
            "permission_scope", "partition"}

def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False)

def digest(value):
    return hashlib.sha256(value).hexdigest()

def now():
    return datetime.now(timezone.utc).isoformat()

def validate_terminal(payload):
    if set(payload) != {"process_outcome", "reason", "cost", "verification"}:
        raise ValueError("INVALID_TERMINAL")
    cost = payload["cost"]
    value = cost.get("wall_seconds")
    if (payload["process_outcome"] not in {"completed", "failed", "interrupted"}
        or not isinstance(payload["reason"], str) or not payload["reason"]
        or isinstance(value, bool) or not isinstance(value, (int, float))
        or not math.isfinite(value) or value < 0
        or payload["verification"] != {"status":"not_evaluated", "reason":"recorder cannot certify physics"}):
        raise ValueError("INVALID_TERMINAL")
    if cost.get("source") != "caller_reported":
        raise ValueError("INVALID_COST_SOURCE")
    missing = cost.get("unavailable", {})
    if not isinstance(missing, dict):
        raise ValueError("INVALID_MISSING_COST")
    if set(missing) & (set(cost) - {"source", "unavailable"}):
        raise ValueError("COST_VALUE_AND_UNAVAILABLE")
    required = {"device_seconds", "compile_seconds", "inference_seconds", "solve_seconds", "verification_seconds"}
    if not required <= missing.keys() or any(not isinstance(v,str) or not v for v in missing.values()):
        raise ValueError("MISSING_COST_REASON")

class Recorder:
    def __init__(self, database):
        self.path = Path(database).absolute()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY, metadata TEXT NOT NULL,
                metadata_hash TEXT NOT NULL, seal TEXT);
            CREATE TABLE IF NOT EXISTS events (
                run_id TEXT NOT NULL REFERENCES runs(run_id), seq INTEGER NOT NULL,
                event_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
                body TEXT NOT NULL, log BLOB,
                PRIMARY KEY(run_id,seq), UNIQUE(run_id,event_key));
            """)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def create(self, metadata):
        if not isinstance(metadata, dict) or not REQUIRED <= metadata.keys():
            raise ValueError("missing run provenance")
        for key in ("task_id", "run_id", "attempt_id"):
            if not isinstance(metadata[key], str) or not metadata[key].strip():
                raise ValueError("invalid identity: " + key)
        for key in ("environment", "plan", "units"):
            value = metadata[key]
            if not isinstance(value, dict) or not value:
                raise ValueError("invalid provenance object: " + key)
            if any(not isinstance(k, str) or not k.strip() for k in value):
                raise ValueError("invalid provenance key: " + key)
        if any(not isinstance(v, str) or not v.strip() for v in metadata["units"].values()):
            raise ValueError("invalid units")
        for key in ("permission_scope", "partition"):
            if not isinstance(metadata[key], str) or not metadata[key].strip():
                raise ValueError("invalid provenance text: " + key)
        for key in REQUIRED:
            if not metadata[key]:
                raise ValueError("empty provenance: " + key)
        for key, length in [("project_sha",40),("upstream_sha",40),
                            ("physics_sha256",64),("gate_sha256",64)]:
            value = metadata[key]
            if not isinstance(value,str) or len(value)!=length or any(c not in "0123456789abcdef" for c in value):
                raise ValueError("invalid digest: " + key)
        raw = encode(metadata)
        with self._db() as db:
            row = db.execute("SELECT metadata FROM runs WHERE run_id=?", (metadata["run_id"],)).fetchone()
            if row:
                if row[0] != raw:
                    raise ValueError("RUN_CONFLICT")
                return metadata["run_id"]
            db.execute("INSERT INTO runs VALUES (?,?,?,NULL)",
                       (metadata["run_id"],raw,digest(raw.encode())))
        return metadata["run_id"]

    def append(self, run_id, event_key, category, payload, *, producer, log=None):
        if (not all(isinstance(v, str) and v.strip() for v in (run_id, event_key, producer, category))
                or category not in CATEGORIES):
            raise ValueError("invalid event header")
        if not isinstance(payload,dict):
            raise ValueError("payload must be an object")
        if log is not None and not isinstance(log,bytes):
            raise ValueError("log must be exact bytes")
        request = {"category":category,"payload":payload,"producer":producer,
                   "log_sha256":None if log is None else digest(log)}
        if event_key == "terminal" and (category != "Outcome" or
                set(payload) != {"process_outcome", "reason", "cost", "verification"}):
            raise ValueError("terminal must use finish")
        if event_key == "terminal":
            validate_terminal(payload)
        fingerprint = digest(encode(request).encode())
        with self._db() as db:
            row = db.execute("SELECT metadata,seal FROM runs WHERE run_id=?",(run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            prior = db.execute("SELECT fingerprint,seq FROM events WHERE run_id=? AND event_key=?",(run_id,event_key)).fetchone()
            if prior:
                if prior[0]!=fingerprint:
                    raise ValueError("EVENT_CONFLICT")
                saved = db.execute("SELECT body,log FROM events WHERE run_id=? AND seq=?", (run_id, prior[1])).fetchone()
                body = json.loads(saved[0])
                recorded = {k: body[k] for k in ("category", "payload", "producer", "log_sha256")}
                if (digest(encode(recorded).encode()) != fingerprint or body["event_key"] != event_key
                    or body["run_id"] != run_id or body["seq"] != prior[1]
                    or (None if saved[1] is None else digest(saved[1])) != body["log_sha256"]):
                    raise ValueError("RECEIPT_CORRUPT")
                return prior[1]
            if row[1] is not None:
                raise ValueError("SEALED")
            if db.execute("SELECT 1 FROM events WHERE run_id=? AND event_key='terminal'", (run_id,)).fetchone():
                raise ValueError("TERMINAL_RECORDED")
            seq = db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM events WHERE run_id=?",(run_id,)).fetchone()[0]
            meta = json.loads(row[0])
            body = {**request,"schema":"trajectory/v0.1", "task_id":meta["task_id"],
                    "run_id":run_id,"attempt_id":meta["attempt_id"],"seq":seq,
                    "time_utc":now(),"provenance_sha256":digest(row[0].encode()),
                    "event_key":event_key}
            db.execute("INSERT INTO events VALUES (?,?,?,?,?,?)",(run_id,seq,event_key,fingerprint,encode(body),log))
            return seq

    def finish(self, run_id, *, outcome, wall_seconds, reason, unavailable):
        if outcome not in {"completed","failed","interrupted"}:
            raise ValueError("invalid process outcome")
        if isinstance(wall_seconds,bool) or not isinstance(wall_seconds,(int,float)) or not math.isfinite(wall_seconds) or wall_seconds<0:
            raise ValueError("invalid measured wall time")
        if not reason or not isinstance(unavailable,dict) or any(not isinstance(v,str) or not v for v in unavailable.values()):
            raise ValueError("missing reason for unavailable measurements")
        return self.append(run_id,"terminal","Outcome",{
            "process_outcome":outcome,"reason":reason,
            "cost":{"wall_seconds":wall_seconds,"source":"caller_reported", "unavailable":{
                **{k:"not instrumented by this recorder" for k in ("device_seconds", "compile_seconds", "inference_seconds", "solve_seconds", "verification_seconds")},
                **unavailable}},
            "verification":{"status":"not_evaluated","reason":"recorder cannot certify physics"}},producer="recorder")

    def read(self, run_id, after_seq=0, limit=100):
        if type(after_seq)!=int or after_seq<0 or type(limit)!=int or not 1<=limit<=1000:
            raise ValueError("invalid cursor")
        with self._db() as db:
            if not db.execute("SELECT 1 FROM runs WHERE run_id=?",(run_id,)).fetchone():
                raise KeyError(run_id)
            rows = db.execute("SELECT body FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",(run_id,after_seq,limit+1)).fetchall()
        events = [json.loads(row[0]) for row in rows[:limit]]
        return {"events":events,"next_seq":events[-1]["seq"] if events else after_seq,"has_more":len(rows)>limit}

    def log_bytes(self, run_id, seq):
        with self._db() as db:
            row=db.execute("SELECT log FROM events WHERE run_id=? AND seq=?",(run_id,seq)).fetchone()
            if row is None: raise KeyError((run_id,seq))
            return row[0]

    def _manifest(self, db, run_id):
        row=db.execute("SELECT metadata,metadata_hash FROM runs WHERE run_id=?",(run_id,)).fetchone()
        if row is None: raise KeyError(run_id)
        if digest(row[0].encode())!=row[1]: raise ValueError("METADATA_CORRUPT")
        records=[]
        meta = json.loads(row[0])
        for seq,body,log,key,fingerprint in db.execute("SELECT seq,body,log,event_key,fingerprint FROM events WHERE run_id=? ORDER BY seq",(run_id,)):
            event=json.loads(body)
            request = {k:event[k] for k in ("category", "payload", "producer", "log_sha256")}
            if event["event_key"] != key or digest(encode(request).encode()) != fingerprint:
                raise ValueError("EVENT_COLUMNS_CORRUPT")
            if seq!=len(records)+1 or event["seq"]!=seq or event["run_id"]!=run_id:
                raise ValueError("EVENT_SEQUENCE_CORRUPT")
            if (event["task_id"] != meta["task_id"] or event["attempt_id"] != meta["attempt_id"]
                    or event["provenance_sha256"] != row[1]):
                raise ValueError("PROVENANCE_MISMATCH")
            actual=None if log is None else digest(log)
            if actual!=event["log_sha256"]: raise ValueError("LOG_CORRUPT")
            records.append({"seq":seq,"event_sha256":digest(body.encode()),"log_sha256":actual})
        if not records: raise ValueError("NO_EVENTS")
        terminal=db.execute("SELECT body FROM events WHERE run_id=? AND event_key='terminal'",(run_id,)).fetchone()
        if terminal is None or json.loads(terminal[0])["category"]!="Outcome":
            raise ValueError("NO_TERMINAL_EVENT")
        final = json.loads(terminal[0])
        validate_terminal(final["payload"])
        if final["seq"] != records[-1]["seq"]:
            raise ValueError("TERMINAL_NOT_LAST")
        return {"schema":"seal/v0.1","metadata_sha256":row[1],"events":records,
                "scientific_signature":None}

    def seal(self, run_id):
        with self._db() as db:
            manifest=self._manifest(db,run_id)
            raw=encode(manifest)
            old=db.execute("SELECT seal FROM runs WHERE run_id=?",(run_id,)).fetchone()[0]
            if old is not None and old!=raw: raise ValueError("SEAL_MISMATCH")
            db.execute("UPDATE runs SET seal=? WHERE run_id=?",(raw,run_id))
            return {"manifest":manifest,"sha256":digest(raw.encode())}

    def verify(self, run_id, expected_sha256):
        with self._db() as db:
            manifest=self._manifest(db,run_id)
            raw=encode(manifest)
            seal=db.execute("SELECT seal FROM runs WHERE run_id=?",(run_id,)).fetchone()[0]
            if seal!=raw or digest(raw.encode())!=expected_sha256:
                raise ValueError("INTEGRITY_ERROR")
            return True

    def recovery_index(self):
        with self._db() as db:
            result=[]
            for run_id,meta,seal in db.execute("SELECT run_id,metadata,seal FROM runs ORDER BY run_id"):
                last=db.execute("SELECT seq FROM events WHERE run_id=? ORDER BY seq DESC LIMIT 1",(run_id,)).fetchone()
                terminal=db.execute("SELECT body FROM events WHERE run_id=? AND event_key='terminal'",(run_id,)).fetchone()
                result.append({"run_id":run_id,"task_id":json.loads(meta)["task_id"],
                    "last_seq":0 if last is None else last[0],"sealed":seal is not None,
                    "terminal_recorded":terminal is not None,"integrity":"unchecked",
                    "recovery":"read_only_reconcile; never restart computation automatically"})
            return result
