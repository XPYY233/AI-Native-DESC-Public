"""Fixed worker/observer bridge. Does not authorize a run or apply patches."""
import hashlib,importlib,json
from pathlib import Path
from .observer import ReadOnlyObserver
from .stream import TrajectorySink,UPSTREAM

EXPECTED_WRAPPER_SHA256="e0c6f160bd224bd2db18c27a3e03769b827e1b3033059953268f904ad41f36ae"


def prepare(manifest,output):
    config=manifest.get('observation',{'enabled':False,'build_lock':None})
    if not isinstance(config,dict) or set(config)!={'enabled','build_lock'} or type(config['enabled']) is not bool:
        raise ValueError('INVALID_OBSERVATION_CONFIG')
    if not config['enabled']:
        if config['build_lock'] is not None:raise ValueError('DISABLED_OBSERVATION_BUILD_LOCK')
        return None,None
    if config['build_lock']!={'upstream_sha':UPSTREAM,'wrapper_sha256':EXPECTED_WRAPPER_SHA256}:
        raise ValueError('OBSERVER_BUILD_LOCK_MISMATCH')
    source=Path(manifest['backend']['source']).resolve()
    wrapper=importlib.import_module('desc.optimize._desc_wrappers')
    path=Path(wrapper.__file__).resolve()
    if path!=source/'desc/optimize/_desc_wrappers.py' or hashlib.sha256(path.read_bytes()).hexdigest()!=EXPECTED_WRAPPER_SHA256:
        raise ValueError('OBSERVER_WRAPPER_NOT_INSTALLED')
    # Reject runtime function replacement even when an unchanged file is present.
    if Path(wrapper._optimize_desc_least_squares.__code__.co_filename).resolve()!=path:
        raise ValueError('OBSERVER_WRAPPER_RUNTIME_MISMATCH')
    execution=manifest.get('execution')
    if not isinstance(execution,dict) or set(execution)!={'run_id','attempt_id','trajectory_database'}:
        raise ValueError('OBSERVATION_EXECUTION_IDENTITY')
    if execution['run_id']!=manifest['run_id'] or execution['attempt_id']!=manifest['run_id']+'-a1':
        raise ValueError('OBSERVATION_EXECUTION_IDENTITY')
    database=Path(execution['trajectory_database']).resolve()
    if database!=Path(output).resolve()/'trajectory.sqlite':raise ValueError('OBSERVATION_DATABASE_SCOPE')
    sink=TrajectorySink(database,execution['run_id'],execution['attempt_id'])
    return ReadOnlyObserver(sink),sink


def close(observer,sink,output,solve_failed):
    if observer is None:return
    try:
        sink.close(observer.receipt())
    except BaseException as exc:
        # Keep failure outside observer namespace (which may be unavailable).
        record={'observation_complete':False,'error_type':type(exc).__name__,'reason':str(exc),'receipt':observer.receipt(),'solve_failed':solve_failed,'scientific_acceptance':'not_evaluated'}
        try:(Path(output)/'observation-close-error.json').write_text(json.dumps(record,allow_nan=False)+'\n')
        except BaseException:pass # Preserve active solver exception even when error recording fails.
        if not solve_failed:raise
