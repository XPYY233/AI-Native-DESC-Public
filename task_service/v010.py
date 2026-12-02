"""Candidate local API over the controlled DESC service, not B03 certification.

No scientific backend is imported here. Operator policy and approved run cards
remain mandatory; fixture submission is deliberately not a fallback.
"""
import json
from pathlib import Path

from .service import Fault, digest, ident

SCHEMA_VERSION = "v010-candidate/v1"


def response(operation, *, data=None, error=None):
    """Versioned candidate envelope; explicitly NOT the t02c tool contract."""
    if error is None and operation == "run_package" and isinstance(data, dict) and data.get("ok") is False:
        error = {"code": "PACKAGE_VERIFICATION_FAILED", "type": "PackageVerificationError",
                 "details": list(data.get("errors", ["package verification failed"]))}
        data = None
    result = {"ok": error is None, "schema_version": SCHEMA_VERSION,
              "operation": operation}
    result["data" if error is None else "error"] = data if error is None else error
    return result


def call(operation, service, **arguments):
    """Public wire API; helpers below are internal Python data adapters.

    Every operation emits the same candidate envelope, including failures.
    Null provenance means unavailable, never an invented raw-file digest.
    """
    operations = {name: globals()[name] for name in (
        "import_task", "inspect_task", "configure_solver", "prepare_desc_plan",
        "submit_solve", "inspect_run", "read_results", "verify_run", "run_package")}
    if not isinstance(operation, str) or operation not in operations:
        return response("invalid_operation", error={"code": "INVALID_ARGUMENT", "type": "Fault"})
    try:
        return response(operation, data=operations[operation](service, **arguments))
    except (TypeError, KeyError) as exc:
        return response(operation, error={"code": "INVALID_ARGUMENT", "type": type(exc).__name__})
    except (ValueError, OSError) as exc:
        return response(operation, error={"code": str(exc), "type": type(exc).__name__})


def import_task(service, file_id, kind):
    """Resolve an already registered immutable object, not an arbitrary filename."""
    if kind not in ("physical-input", "historical-result"):
        raise Fault("INVALID_ARGUMENT")
    obj = service.inspect_object(ident(file_id), "physics")
    actual = obj["body"]["source_kind"]
    if kind != actual:
        raise Fault("SOURCE_KIND_MISMATCH")
    spec = obj["body"].get("spec", {})
    is_raw = spec.get("format") == "desc-raw-import-only/v1"
    if is_raw:
        from native_tools.raw_reference_import import EXPECTED
        case_id = spec.get("case_id")
        raw = spec.get("raw_sha256")
        compatibility = spec.get("compatibility")
        if (not isinstance(case_id, str) or case_id not in EXPECTED
                or raw != EXPECTED[case_id]
                or not isinstance(compatibility, dict)
                or compatibility.get("status") != "import-only"
                or compatibility.get("executable") is not False):
            raise Fault("RAW_INTEGRITY")
        # Existing raw wrapper records predate a dedicated source_ref field.
        # Their case_id is immutable provenance; never substitute a registry ID.
        source_ref = case_id
        return {"task_id": file_id, "source_kind": actual,
                "physics_sha256": obj["sha256"], "source_ref": source_ref,
                "raw_sha256": raw, "missing": [], "capability": "import-only",
                "executable": False, "compatibility": compatibility}
    return {"task_id": file_id, "source_kind": actual,
            "physics_sha256": obj["sha256"], "source_ref": file_id,
            "raw_sha256": None,
            "missing": [{"field": "raw_sha256", "reason": "registry stores normalized object, not raw file bytes"}],
            "capability": "solvable" if actual == "physical-input" else "view-only",
            "executable": actual == "physical-input"}


def inspect_task(service, task_id):
    return service.inspect_object(ident(task_id), "physics")


def configure_solver(service, task_id, configuration):
    body = {"task_id": ident(task_id), "configuration": configuration}
    # Different plans must not overwrite a previous immutable plan.
    result = service.put("plan-" + digest(body), "plan", body)
    return {**result, "plan_id": result["id"], "task_id": task_id}


def prepare_desc_plan(service, task_id, plan):
    """Validate existing native SolvePlan without authorization or dispatch."""
    from desc_execution.contract import validate
    obj = inspect_task(service, task_id)
    physical = obj["body"]
    if physical["source_kind"] != "physical-input":
        raise Fault("HISTORY_VIEW_ONLY")
    _, plan_sha = validate(physical["spec"], plan)
    return {"task_id": task_id, "plan": plan, "physics_sha256": obj["sha256"],
            "plan_sha256": plan_sha, "authorized": False, "solver_executed": False}


def submit_solve(service, request, plan=None):
    """Use DescService's native request/plan, preserving its exact identity.

    The draft configure_solver build_sha has no documented mapping to the
    native run card's source/build locks. Such stored draft plans are preparation
    only, never silently translated or treated as approved native plans.
    """
    from desc_execution.service import DescService
    if not isinstance(request, dict):
        raise Fault("INVALID_REQUEST")
    if "fixture" in request:
        raise Fault("INVALID_REQUEST")
    if "plan_id" in request:
        raise Fault("UNSUPPORTED_CONFIGURATION")
    if set(request) != {"task_id", "gate_id", "request_id"} or not isinstance(plan, dict):
        raise Fault("INVALID_REQUEST")
    for value in request.values():
        ident(value)
    if not isinstance(service, DescService):
        raise Fault("DESC_SERVICE_REQUIRED")
    service._policy("submit")
    physics = service.inspect_object(ident(request["task_id"]), "physics")
    body = physics.get("body", {})
    if body.get("source_kind") != "physical-input": raise Fault("HISTORY_VIEW_ONLY")
    if body.get("spec", {}).get("format") == "desc-raw-import-only/v1": raise Fault("IMPORT_ONLY_NOT_EXECUTABLE")
    # No backend defaults, authorization booleans, or fixture fallback.
    return service.submit_desc(request, plan)


def _run(service, run_id):
    from desc_execution.service import DescService
    run_id = ident(run_id)
    if isinstance(service, DescService):
        return service.get_desc(run_id)
    return service.get(run_id)


def inspect_run(service, run_id, after_seq=0, limit=100):
    if type(after_seq) is not int or after_seq < 0 or type(limit) is not int or not 1 <= limit <= 1000:
        raise Fault("INVALID_CURSOR")
    row = _run(service, run_id)
    if "snapshot" not in row:
        return {"status": row, "events": service.events(run_id, after_seq, limit),
                "execution_kind": "engineering-fixture", "scientific_verification": "not_evaluated"}
    manifest = json.loads(row["snapshot"])
    execution = manifest["execution"]
    database = Path(execution["trajectory_database"])
    view = None
    if database.is_file():
        from desc_observation.run_view import inspect_run as read_view
        view = read_view(database, run_id, execution["attempt_id"],
                         output_root=manifest["backend"]["output_root"], include_timeline=True)
    timeline = view["timeline"] if view else []
    remaining = [e for e in timeline if e["seq"] > after_seq]
    page = remaining[:limit]
    return {"status": row, "execution_kind": "desc-controlled", "view": view,
            "events": {"events": page, "next_seq": page[-1]["seq"] if page else after_seq,
                       "has_more": len(remaining) > limit},
            "missing": [] if view else [{"field": "trajectory", "reason": "not yet durably available"}],
            "scientific_verification": "not_evaluated"}


def _verification():
    return {"status": "not_evaluated", "scope": [], "evidence": [], "signature_status": "unsigned"}


def read_results(service, run_id, quantity):
    if quantity not in ("artifacts", "logs", "observations", "resources"):
        _run(service, run_id)
        raise Fault("UNSUPPORTED_QUANTITY")
    result = inspect_run(service, run_id)
    view = result.get("view")
    return {"run_id": run_id, "quantity": quantity, "data": view[quantity] if view else None,
            "verification": _verification(),
            "missing": [] if view else [{"field": quantity, "reason": "no scientific trajectory available"}]}


def verify_run(service, run_id, action="status", verification_id=None):
    _run(service, run_id)  # Unknown identities never receive a fake pending report.
    if action not in ("status", "report"):
        raise Fault("UNSUPPORTED_VERIFICATION_ACTION")
    if verification_id is not None:
        raise Fault("NOT_FOUND")
    return {"run_id": run_id, "verification_id": None, "verification": _verification(),
            "missing": [{"field": "scientific_verification", "reason": "no independent certificate issued"}]}


def run_package(service, run_id=None, action="export", workspace_id=None, **kwargs):
    from .run_package import export_snapshot, verify_package
    if action == "reproduce":
        raise Fault("NOT_AUTHORIZED")
    if action == "verify":
        if workspace_id is None or run_id is not None or kwargs:
            raise Fault("INVALID_ARGUMENT")
        return verify_package(workspace_id)
    if service is None:
        raise Fault("SERVICE_REQUIRED")
    service._policy()
    if action != "export" or workspace_id is None or kwargs:
        raise Fault("INVALID_ARGUMENT")
    service._policy("write")
    result = inspect_run(service, run_id)
    row = result["status"]
    if "snapshot" in row:
        manifest = json.loads(row["snapshot"])
        request = manifest["request"]
        plan = manifest["plan"]
    else:
        request = {"task_id": row["physics_id"], "gate_id": row["gate_id"]}
        plan = service.inspect_object(row["plan_id"], "plan")
    view = result.get("view") or {}
    events = view.get("timeline")
    if events is None:
        events = list(result["events"]["events"])
        page = result["events"]
        while page["has_more"]:
            page = service.events(run_id, page["next_seq"], 1000)
            events.extend(page["events"])
    receipt = row.get("receipt") or row.get("result")
    snapshot = {"schema": "v010-run-snapshot/v1", "run": row,
                "input_plan": {"physics": inspect_task(service, request["task_id"]),
                               "plan": plan, "gate": service.inspect_object(request["gate_id"], "gate")},
                "events": events,
                "receipts": json.loads(receipt) if receipt else None,
                "resource": view.get("resources"), "environment": None,
                "artifacts": view.get("artifacts"), "view": view or None,
                "logs": view.get("logs"),
                "trajectory_seal": (json.loads(receipt).get("trajectory_seal") if receipt else None),
                "scientific_verification": _verification()}
    service._policy("write")  # Recheck after snapshot reads, before first file write.
    result_directory = None
    if "snapshot" in row and row["state"] == "completed":
        result_directory = Path(manifest["backend"]["output_root"]) / run_id
    return export_snapshot(snapshot, workspace_id, result_directory=result_directory)
