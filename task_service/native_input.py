"""Explicit user-supplied SI, fixed-iota input for the native-product contract."""
import hashlib
import json

from desc_execution.contract import validate
from .service import Fault, digest, ident


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Fault('DUPLICATE_JSON_FIELD')
    return result


def configure_gate(service, protocol_id, protocol_bytes):
    """Only the server operator supplies this protocol when starting the service."""
    if not 0 < len(protocol_bytes) <= 262144:
        raise Fault('INVALID_PROTOCOL_SIZE')
    text = protocol_bytes.decode('utf-8')
    gate = {'protocol_id': ident(protocol_id),
            'protocol_sha256': hashlib.sha256(protocol_bytes).hexdigest()}
    gate_id = 'gate-' + digest(gate)
    service.put(gate_id, 'gate', gate)
    return gate_id, gate, text


def register(service, frozen_gate, source_json, source_sha256, plan, units, closure):
    service._policy('write')
    if units != 'SI' or closure != 'fixed_iota':
        raise Fault('UNSUPPORTED_PHYSICS_CONVENTION')
    raw = source_json.encode('utf-8')
    if not 0 < len(raw) <= 131072 or hashlib.sha256(raw).hexdigest() != source_sha256:
        raise Fault('ORIGINAL_INPUT_MISMATCH')
    try:
        spec = json.loads(raw, object_pairs_hook=unique_object)
        _, plan_sha = validate(spec, plan)
    except (RecursionError, OverflowError, UnicodeError) as exc:
        raise Fault('INVALID_NATIVE_INPUT') from exc
    gate_id, gate, protocol = frozen_gate
    task_id = 'native-' + source_sha256
    physics = {'source_kind': 'physical-input', 'spec': spec}
    with service._db() as db:
        policy = service._policy('write')
        stored_gate, gate_sha = service._object(db, gate_id, 'gate')
        if gate != stored_gate or gate['protocol_sha256'] not in policy['allowed_gate_sha256']:
            raise Fault('GATE_NOT_AUTHORIZED')
        saved = service._put_immutable(db, task_id, 'physics', physics)
        db.execute('CREATE TABLE IF NOT EXISTS native_input_originals '
                   '(task_id TEXT PRIMARY KEY, original BLOB NOT NULL)')
        db.execute('INSERT OR IGNORE INTO native_input_originals VALUES (?,?)', (task_id, raw))
        if db.execute('SELECT original FROM native_input_originals WHERE task_id=?',
                      (task_id,)).fetchone()[0] != raw:
            raise Fault('ORIGINAL_INPUT_MISMATCH')
    return {'task_id': task_id, 'source_sha256': source_sha256, 'physics': spec,
            'physics_sha256': saved['sha256'], 'units': units, 'closure': closure,
            'plan': plan, 'plan_sha256': plan_sha, 'gate_id': gate_id,
            'gate': gate, 'gate_sha256': gate_sha, 'protocol_text': protocol,
            'authorized': False, 'solver_executed': False}
