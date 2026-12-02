"""Read-only event adapter for an existing accepted-step callback.

No DESC import, monkeypatch, controller, residual evaluation, or solver mutation.
Transport receives JSON text, never live arrays or solver args. This is trusted
in-process instrumentation, not a sandbox against arbitrary Python code.
"""
import hashlib
import json
import math


def _snapshot(x):
    # Host conversion may synchronize a device; its overhead is not free.
    value=x.tolist()
    if not isinstance(value,list) or any(isinstance(v,(list,dict,bool)) or not isinstance(v,(int,float)) or not math.isfinite(v) for v in value):
        raise ValueError('EXPECTED_FINITE_VECTOR')
    return [float(v) for v in value]


class ReadOnlyObserver:
    """Return False ALWAYS: sink returns/exceptions cannot request termination.

    The only online event here is accepted_state_callback. No initial state,
    rejected step, cost, residual or trust radius is inferred from callback x.
    A bounded event cap prevents unbounded observation memory; dropped events
    and errors are explicit in receipt(). Sink latency remains a caller risk.
    """
    def __init__(self,sink=None,*,enabled=True,max_events=1000):
        if type(enabled) is not bool or type(max_events) is not int or max_events<0:raise ValueError('INVALID_OBSERVER_CONFIG')
        if enabled and not callable(sink):raise ValueError('ENABLED_OBSERVER_REQUIRES_SINK')
        self.enabled=enabled;self.sink=sink;self.max_events=max_events
        self.calls=0;self.emitted=0;self.dropped=0;self.errors=[]

    def __call__(self,x,*args):
        if not self.enabled:return False
        self.calls+=1
        if self.calls>self.max_events:
            self.dropped+=1
            return False
        try:
            vector=_snapshot(x)
            raw=json.dumps(vector,separators=(',',':'),allow_nan=False)
            event={'schema':'desc-observation/v1','seq':self.calls,'kind':'accepted_state_callback','availability':'online','online_vs_posthoc':'online','observations':{'accepted_state_only':True},'source':'desc.optimize.least_squares.lsqtr callback after acceptance','accepted_callback_index':self.calls,'x':vector,'x_sha256':hashlib.sha256(raw.encode()).hexdigest(),'control_allowed':False,'unavailable':{'rejected_trials':'not exposed by callback','cost':'not supplied; observer does not reevaluate residual','trust_radius':'not supplied','iteration':'callback index is not optimizer iteration'}}
            payload=json.dumps(event,sort_keys=True,allow_nan=False)
            self.sink(payload)
            self.emitted+=1
        except BaseException as exc:
            # Isolate observational failures, including attempted SystemExit.
            # This does NOT intercept solver exceptions outside this adapter.
            if len(self.errors)<10:self.errors.append({'kind':'diagnostic_error','seq':self.calls,'source':'readonly_observer','online_vs_posthoc':'online','callback_index':self.calls,'type':type(exc).__name__})
        return False

    def receipt(self):
        return {'enabled':self.enabled,'callback_calls':self.calls,'emitted':self.emitted,'dropped':self.dropped,'errors':list(self.errors),'complete':self.dropped==0 and not self.errors,'scientific_acceptance':'not_evaluated'}


def posthoc_history(allx):
    """Explicit post-return history, never labeled live or rejected trials."""
    return [{'schema':'desc-observation/v1','seq':i,'kind':'history_state','availability':'posthoc','history_index':i,'x':_snapshot(x),'control_allowed':False} for i,x in enumerate(allx)]
