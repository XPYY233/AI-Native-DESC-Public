"""Offline engineering evidence, not a signed scientific/reproduction package.

The caller MUST authorize every snapshot component before calling export_snapshot.
No service, solver, network, source path copying, or signature issuance occurs here.
Logs and all other contents remain local-only; publishing needs separate consent.
"""
import hashlib
import json
import os
import re
import stat
from pathlib import Path

SCHEMA = "v010-engineering-package/v1"
RESULT_SCHEMA = "desc-equilibrium-package/v1"
SNAPSHOT_SCHEMA = "v010-run-snapshot/v1"
FIELDS = ("run", "input_plan", "events", "receipts", "resource", "environment",
          "artifacts", "view", "logs", "trajectory_seal", "scientific_verification")
TYPES = {"run": (dict,), "input_plan": (dict,), "events": (list, dict),
         "receipts": (dict, list), "resource": (dict,), "environment": (dict,),
         "artifacts": (dict, list), "view": (dict,), "logs": (dict, list),
         "trajectory_seal": (dict,), "scientific_verification": (dict,)}
MAX_BYTES = 64 * 1024 * 1024
SCIENCE = {"status": "not_evaluated", "signature_status": "unsigned",
           "reason": "engineering integrity only; no scientific verification performed"}


def _encode(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                       separators=(",", ":")) + "\n").encode("utf-8")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _decode(raw):
    def invalid(value):
        raise ValueError("nonfinite JSON value")
    return json.loads(raw, object_pairs_hook=_pairs, parse_constant=invalid)


def _snapshot(snapshot):
    if not isinstance(snapshot, dict) or set(snapshot) - set(FIELDS) - {"schema"}:
        raise ValueError("unknown snapshot fields")
    if snapshot.get("schema", SNAPSHOT_SCHEMA) != SNAPSHOT_SCHEMA:
        raise ValueError("unsupported snapshot schema")
    result = {"schema": SNAPSHOT_SCHEMA}
    for field in FIELDS:
        value = snapshot.get(field)
        if value is not None and not isinstance(value, TYPES[field]):
            raise ValueError("invalid snapshot field: " + field)
        result[field] = value
    run = result["run"]
    if not isinstance(run, dict):
        raise ValueError("run is required")
    run_id = run.get("run_id", run.get("id"))
    if not isinstance(run_id, str) or not run_id or len(run_id) > 128:
        raise ValueError("run identity is required")
    # Round trip rejects non-JSON/nonfinite values before touching the destination.
    return _decode(_encode(result))


def _directory(path):
    """Open every path component without following symlinks (including parents)."""
    path = Path(path)
    if ".." in path.parts:
        raise ValueError("parent traversal is forbidden")
    absolute = path.absolute()
    fd = os.open(absolute.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in absolute.parts[1:]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read(fd, name):
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("not a private regular file")
        if info.st_size > MAX_BYTES:
            raise ValueError("package member too large")
        raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("package member too large")
        return raw


def _write(fd, name, raw):
    handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=fd)
    with os.fdopen(handle, "wb") as stream:
        stream.write(raw)


def _result_record(directory_fd, copy_to=None):
    """Stream the fixed-name artifact through descriptors rooted in the authorized run."""
    handle = os.open("result.h5", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    with os.fdopen(handle, "rb") as source:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_size == 0 or info.st_nlink != 1:
            raise ValueError("invalid equilibrium file")
        checksum = hashlib.sha256()
        size = 0
        for block in iter(lambda: source.read(1024 * 1024), b""):
            checksum.update(block)
            size += len(block)
            if copy_to is not None:
                copy_to.write(block)
        after = os.fstat(handle)
        if (size, info.st_mtime_ns, info.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("equilibrium file changed during read")
        return {"sha256": checksum.hexdigest(), "size_bytes": size}


def _expected_result(snapshot):
    item = (snapshot.get("artifacts") or {}).get("result") or {}
    worker = (snapshot.get("receipts") or {}).get("worker") or {}
    sha = worker.get("result_sha256")
    if (snapshot["run"].get("state") != "completed" or item.get("available") is not True
            or not isinstance(sha, str) or not re.fullmatch("[a-f0-9]{64}", sha)
            or item.get("sha256") != sha or item.get("expected_sha256") != sha
            or type(item.get("bytes")) is not int or item["bytes"] <= 0):
        raise ValueError("missing verified result receipt")
    return {"sha256": sha, "size_bytes": item["bytes"]}


def export_snapshot(snapshot, target_directory, *, result_directory=None):
    """Write an already-authorized snapshot into a NEW private local directory.

    Completed native solves include the actual receipt-bound HDF5 file.
    Engineering-only snapshots retain the original evidence format.
    A partial write has no valid manifest and is intentionally not auto-deleted.
    """
    snapshot = _snapshot(snapshot)
    payloads = {field + ".json": _encode({"schema": SCHEMA, "field": field,
                                         "data": snapshot[field]}) for field in FIELDS}
    if any(len(raw) > MAX_BYTES for raw in payloads.values()):
        raise ValueError("package member too large")
    manifest = {"schema": SCHEMA, "snapshot_schema": SNAPSHOT_SCHEMA,
                "kind": "engineering-evidence", "sharing": "local_only",
                "scientific_verification": dict(SCIENCE),
                "missing": [field for field in FIELDS if snapshot[field] is None],
                "files": {name: {"sha256": hashlib.sha256(raw).hexdigest(),
                                  "size_bytes": len(raw)} for name, raw in payloads.items()}}
    if result_directory is not None:
        expected_result = _expected_result(snapshot)
        manifest["schema"] = RESULT_SCHEMA
        manifest["kind"] = "equilibrium-and-evidence"
    target = Path(target_directory)
    if ".." in target.parts or target.name in ("", ".", ".."):
        raise ValueError("invalid destination")
    parent = _directory(target.parent)
    fd = None
    try:
        os.mkdir(target.name, mode=0o700, dir_fd=parent)
        fd = os.open(target.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                     dir_fd=parent)
        for name, raw in payloads.items():
            _write(fd, name, raw)
        if result_directory is not None:
            source_fd = _directory(result_directory)
            try:
                handle = os.open("result.h5", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=fd)
                with os.fdopen(handle, "wb") as output:
                    record = _result_record(source_fd, output)
                if record != expected_result:
                    raise ValueError("equilibrium differs from saved run receipt")
                manifest["files"]["result.h5"] = record
            finally:
                os.close(source_fd)
        _write(fd, "manifest.json", _encode(manifest))
    finally:
        if fd is not None:
            os.close(fd)
        os.close(parent)
    return {"ok": True, "valid": True, "path": str(target.absolute()),
            "manifest": manifest, "scientific_verification": "not_evaluated",
            "solver_executed": False, "integrity_verified": True,
            "scientific_status": "not_evaluated"}


def verify_package(path):
    """Read fixed members offline; fail closed, never return unverified contents.

    Hashes detect corruption, not authenticity: a replaced manifest is NOT a
    trusted signature. Successful integrity checking grants no scientific claim.
    """
    fd = None
    base = {"read_only": True, "solver_executed": False,
            "scientific_verification": "not_evaluated", "scientific_status": "not_evaluated"}
    try:
        fd = _directory(path)
        names = {field + ".json" for field in FIELDS}
        manifest = _decode(_read(fd, "manifest.json"))
        if not isinstance(manifest, dict) or set(manifest) != {
                "schema", "snapshot_schema", "kind", "sharing",
                "scientific_verification", "missing", "files"}:
            raise ValueError("manifest schema fields differ")
        has_result = manifest["schema"] == RESULT_SCHEMA
        if has_result:
            names.add("result.h5")
        if set(os.listdir(fd)) != names | {"manifest.json"}:
            raise ValueError("unexpected or missing package members")
        if (manifest["schema"] not in (SCHEMA, RESULT_SCHEMA) or manifest["snapshot_schema"] != SNAPSHOT_SCHEMA
                or manifest["kind"] != ("equilibrium-and-evidence" if has_result else "engineering-evidence")
                or manifest["sharing"] != "local_only"
                or manifest["scientific_verification"] != SCIENCE):
            raise ValueError("unsupported manifest schema or claims")
        if not isinstance(manifest["files"], dict) or set(manifest["files"]) != names:
            raise ValueError("manifest filenames differ from fixed allowlist")
        snapshot = {"schema": SNAPSHOT_SCHEMA}
        for field in FIELDS:
            name = field + ".json"
            entry = manifest["files"][name]
            if (not isinstance(entry, dict) or set(entry) != {"sha256", "size_bytes"}
                    or type(entry["size_bytes"]) is not int
                    or not isinstance(entry["sha256"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
                raise ValueError("invalid hash entry")
            raw = _read(fd, name)
            if len(raw) != entry["size_bytes"] or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
                raise ValueError("integrity mismatch: " + name)
            value = _decode(raw)
            if (not isinstance(value, dict) or set(value) != {"schema", "field", "data"}
                    or value["schema"] != SCHEMA or value["field"] != field):
                raise ValueError("member schema mismatch: " + name)
            snapshot[field] = value["data"]
        snapshot = _snapshot(snapshot)
        if has_result:
            actual = _result_record(fd)
            if actual != manifest["files"]["result.h5"] or actual != _expected_result(snapshot):
                raise ValueError("equilibrium integrity mismatch")
        if manifest["missing"] != [field for field in FIELDS if snapshot[field] is None]:
            raise ValueError("missing evidence declaration mismatch")
        return dict(base, ok=True, valid=True, integrity_verified=True,
                    manifest=manifest, snapshot=snapshot)
    except (OSError, ValueError, TypeError, RecursionError) as error:
        return dict(base, ok=False, valid=False, integrity_verified=False, errors=[str(error)])
    finally:
        if fd is not None:
            os.close(fd)
