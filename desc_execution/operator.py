"""Review and approve one registered input, outside the MCP tool interface."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from .authorization import candidate_payload, execution_code_hashes
from .contract import UPSTREAM, digest, encoded, validate
from .service import DescService, project_source_sha
from task_service.service import Fault, ident


def private_json(path, data):
    """Publish a fully written private file and persist the directory update."""
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(encoded(data) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def resolve_source(source):
    source = Path(source).resolve(strict=True)

    def git(*args):
        return subprocess.check_output(["git", "-C", str(source), *args], text=True).strip()

    if git("rev-parse", "HEAD") != UPSTREAM or git("status", "--porcelain"):
        raise Fault("BACKEND_SOURCE_CHANGED")
    if Path(git("rev-parse", "--show-toplevel")).resolve() != source:
        raise Fault("BACKEND_SOURCE_ROOT")
    return str(source)


def assemble(service, db, request, plan, source, python, memory_mib):
    """Compute exactly the same immutable candidate identity at review and approval."""
    for key in ("task_id", "gate_id", "request_id"):
        ident(request[key])
    if set(request) != {"task_id", "gate_id", "request_id"}:
        raise Fault("INVALID_REQUEST")
    physical, physics_sha = service._object(db, request["task_id"], "physics")
    if physical["source_kind"] != "physical-input":
        raise Fault("HISTORY_VIEW_ONLY")
    physics = physical["spec"]
    if physics.get("format") != "desc-native-product/v1":
        raise Fault("IMPORT_ONLY_NOT_EXECUTABLE")
    _, plan_sha = validate(physics, plan)
    if not request["task_id"].startswith("native-"):
        raise Fault("REGISTER_ORIGINAL_INPUT_FIRST")
    original = db.execute("SELECT original FROM native_input_originals WHERE task_id=?",
                          (request["task_id"],)).fetchone()
    if original is None:
        raise Fault("ORIGINAL_INPUT_MISSING")
    original_sha = hashlib.sha256(original[0]).hexdigest()
    if request["task_id"] != "native-" + original_sha or json.loads(original[0]) != physics:
        raise Fault("ORIGINAL_INPUT_MISMATCH")

    gate, gate_sha = service._object(db, request["gate_id"], "gate")
    if gate["protocol_sha256"] not in service._policy()["allowed_gate_sha256"]:
        raise Fault("GATE_NOT_AUTHORIZED")
    wall = plan["wall_seconds"]
    if (not 1 <= wall <= 600 or int(wall) != wall or not 1 <= plan["cpu_threads"] <= 2
            or type(memory_mib) is not int or not 64 <= memory_mib <= 5120):
        raise Fault("RUN_CARD_RESOURCES")
    resources = {"wall_seconds": int(wall), "cpu_percent": plan["cpu_threads"] * 100,
                 "memory_bytes": memory_mib * 1024**2, "swap_bytes": 0}
    output = str((service.database.parent / "results").resolve())
    python = os.path.abspath(python)  # Preserve the selected venv's interpreter symlink.
    source = resolve_source(source)
    backend = {"enabled": True, "python": python, "source": source, "upstream_sha": UPSTREAM,
               "allowed_manifests": [digest({"physics_sha": physics_sha, "plan": plan, "gate_sha": gate_sha})],
               "output_root": output, "max_wall_seconds": int(wall), "max_cpu_threads": plan["cpu_threads"]}
    card = {"schema": "classic-run-card/v2", "request_ids": [request["request_id"]],
            "request": request, "source_commit": UPSTREAM, "project_sha": project_source_sha(),
            "service_database": str(service.database.resolve()), "output_root": output,
            "resources": resources, "observation": {"enabled": False, "build_lock": None},
            "code_sha256": execution_code_hashes()}
    candidate = candidate_payload(physics_sha, plan, gate_sha, backend, card)
    env = candidate["python_identity"]
    versions = env["required_versions"]
    if versions["desc-opt"] != "0.17.4" or not all(versions.values()):
        raise Fault("BACKEND_REQUIRES_DESC_0.17.4_JAX_JAXLIB_NUMPY")
    card["candidate_sha256"] = digest(candidate)
    review = {"schema": "public-solve-review/v1", "request": request, "physics": physics,
              "physics_sha256": physics_sha, "source_sha256": original_sha, "plan": plan,
              "plan_sha256": plan_sha, "gate": gate, "gate_sha256": gate_sha, "resources": resources,
              "project_sha": card["project_sha"], "backend_source": source, "upstream_sha": UPSTREAM,
              "cgroup_tasks_max": 64,
              "backend_python": python, "backend_versions": versions, "backend_environment_sha256": env["installed_sha256"],
              "output_root": output, "service_database": str(service.database.resolve()),
              "code_sha256": card["code_sha256"], "candidate_sha256": card["candidate_sha256"]}
    return review, card, backend


def review_solve(service, request, plan, source, python, memory_mib):
    with service._db() as db:
        review, _, _ = assemble(service, db, request, plan, source, python, memory_mib)
        fingerprint = digest(review)
        directory = service.database.parent / "reviews"
        directory.mkdir(exist_ok=True, mode=0o700)
        private_json(directory / (fingerprint + ".json"), review)
    return {**review, "review_sha256": fingerprint, "approved": False}


def approve_review(service, fingerprint):
    if not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        raise Fault("FULL_REVIEW_SHA256_REQUIRED")
    state = service.database.parent.resolve()
    recorded = json.loads((state / "reviews" / (fingerprint + ".json")).read_text())
    if digest(recorded) != fingerprint:
        raise Fault("REVIEW_INTEGRITY")
    request = recorded["request"]
    # Dispatch holds the same write lock before it can record a launch. A live worker
    # must retain its current card until it seals its terminal receipt.
    with service._db() as db:
        current, card, backend = assemble(service, db, request, recorded["plan"],
                                          recorded["backend_source"], recorded["backend_python"],
                                          recorded["resources"]["memory_bytes"] // 1024**2)
        if digest(current) != fingerprint:
            raise Fault("STALE_REVIEW")
        card["approved"] = True
        card_path = state / "active-run-card.json"
        backend.update(run_card_file=str(card_path),
                       run_card_sha256=hashlib.sha256((encoded(card) + "\n").encode()).hexdigest())
        old = db.execute("SELECT snapshot FROM desc_runs WHERE request_id=?",
                         (request["request_id"],)).fetchone()
        if old and json.loads(old[0])["backend"] != backend:
            raise Fault("REQUEST_CONFLICT")
        previous = json.loads(service.backend_policy.read_text())
        if previous != backend and db.execute("SELECT 1 FROM desc_runs WHERE state='unknown' LIMIT 1").fetchone():
            raise Fault("ACTIVE_OR_UNRECONCILED_RUN")
        count = db.execute("SELECT COUNT(*) FROM desc_runs").fetchone()[0]
        policy = service._policy()
        approved = {**policy, "allow_submit": True, "allow_execute": True,
                    "allowed_fixtures": [], "max_runs": count + (0 if old else 1)}
        # Preserve the historical operator card even after a later run rotates the
        # active card. Its filename is the checksum in the immutable run snapshot.
        archive = state / "approvals"
        archive.mkdir(mode=0o700, exist_ok=True)
        archived = archive / (backend["run_card_sha256"] + ".json")
        if archived.exists():
            if hashlib.sha256(archived.read_bytes()).hexdigest() != backend["run_card_sha256"]:
                raise Fault("APPROVAL_ARCHIVE_INTEGRITY")
        else:
            private_json(archived, card)
        if (previous != backend or policy != approved or not card_path.exists()
                or hashlib.sha256(card_path.read_bytes()).hexdigest() != backend["run_card_sha256"]):
            # An interrupted switch remains disabled. Re-approval of this same review
            # repairs the installation; any stale backend snapshot fails the card hash.
            private_json(service.policy, {**policy, "allow_submit": False, "allow_execute": False,
                                          "max_runs": 0, "allowed_fixtures": []})
            private_json(card_path, card)
            private_json(service.backend_policy, backend)
            private_json(service.policy, approved)
    return {"approved": True, "submitted": False, "review_sha256": fingerprint,
            "request": request, "plan": recorded["plan"],
            "approval_sha256": backend["run_card_sha256"], "archived_card": str(archived)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    review = commands.add_parser("review")
    review.add_argument("pilot", type=Path)
    for name in ("task-id", "gate-id", "request-id", "backend-python", "backend-source"):
        review.add_argument("--" + name, required=True)
    review.add_argument("--plan", type=Path, required=True)
    review.add_argument("--memory-mib", type=int, required=True)
    approve = commands.add_parser("approve")
    approve.add_argument("pilot", type=Path)
    approve.add_argument("--review", required=True)
    args = parser.parse_args()
    state = args.pilot.resolve(strict=True) / "state"
    if not (state / "tasks.sqlite").is_file():
        parser.exit(1, "No registered workspace in this installation. Register the input first.\n")
    try:
        service = DescService(state / "tasks.sqlite", state / "policy.json", state / "backend.json")
        if args.action == "review":
            request = dict(task_id=args.task_id, gate_id=args.gate_id, request_id=args.request_id)
            result = review_solve(service, request, json.loads(args.plan.read_text()), args.backend_source,
                                  args.backend_python, args.memory_mib)
        else:
            print("Approve one real DESC run by entering the complete reviewed SHA-256:", file=sys.stderr, flush=True)
            if sys.stdin.readline().strip() != args.review:
                raise Fault("HUMAN_CONFIRMATION_MISMATCH")
            result = approve_review(service, args.review)
        print(json.dumps(result, indent=2, allow_nan=False))
    except (Fault, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
