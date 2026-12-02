"""Local operator candidate CLI. Never grants solve authorization.

Run with python -m task_service.v010_cli; JSON arguments use the existing native
DescService contracts. Draft configure_solver objects are preparation only.
"""
import argparse
import json
from pathlib import Path

from . import v010
from .service import Fault


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database")
    parser.add_argument("--policy")
    parser.add_argument("--backend-policy")
    commands = parser.add_subparsers(dest="command", required=True)
    cmd = commands.add_parser("import")
    cmd.add_argument("task_id")
    cmd.add_argument("--kind", choices=["physical-input", "historical-result"], required=True)
    cmd = commands.add_parser("inspect-task")
    cmd.add_argument("task_id")
    cmd = commands.add_parser("prepare")
    cmd.add_argument("task_id")
    cmd.add_argument("--plan", required=True, help="native SolvePlan JSON file; no dispatch")
    cmd = commands.add_parser("configure")
    cmd.add_argument("task_id")
    cmd.add_argument("--configuration", required=True)
    cmd = commands.add_parser("submit")
    cmd.add_argument("--request", required=True, help="native task_id/gate_id/request_id JSON file")
    cmd.add_argument("--plan", required=True)
    cmd = commands.add_parser("status")
    cmd.add_argument("run_id")
    cmd.add_argument("--after-seq", type=int, default=0)
    cmd.add_argument("--limit", type=int, default=100)
    cmd = commands.add_parser("read")
    cmd.add_argument("run_id")
    cmd.add_argument("--quantity", choices=["artifacts", "logs", "observations", "resources"], required=True)
    cmd = commands.add_parser("verify")
    cmd.add_argument("run_id")
    cmd = commands.add_parser("export")
    cmd.add_argument("run_id")
    cmd.add_argument("--output", required=True)
    cmd = commands.add_parser("verify-package")
    cmd.add_argument("path")
    cmd = commands.add_parser("reproduce")
    cmd.add_argument("path")
    args = parser.parse_args(argv)
    operation = {"import": "import_task", "inspect-task": "inspect_task",
                 "prepare": "prepare_desc_plan", "configure": "configure_solver",
                 "submit": "submit_solve", "status": "inspect_run", "read": "read_results",
                 "verify": "verify_run", "export": "run_package",
                 "verify-package": "run_package", "reproduce": "run_package"}[args.command]
    if args.command == "verify-package":
        result = v010.call("run_package", None, action="verify", workspace_id=args.path)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["ok"] else 1
    try:
        if not all((args.database, args.policy, args.backend_policy)):
            raise Fault("SERVICE_CONFIGURATION_REQUIRED")
        from desc_execution.service import DescService
        service = DescService(args.database, args.policy, args.backend_policy)
        load = lambda path: json.loads(Path(path).read_text(encoding="utf-8"))
        if args.command == "import":
            result = v010.import_task(service, args.task_id, args.kind)
        elif args.command == "inspect-task":
            result = v010.inspect_task(service, args.task_id)
        elif args.command == "prepare":
            result = v010.prepare_desc_plan(service, args.task_id, load(args.plan))
        elif args.command == "configure":
            result = v010.configure_solver(service, args.task_id, load(args.configuration))
        elif args.command == "submit":
            result = v010.submit_solve(service, load(args.request), load(args.plan))
        elif args.command == "status":
            result = v010.inspect_run(service, args.run_id, args.after_seq, args.limit)
        elif args.command == "read":
            result = v010.read_results(service, args.run_id, args.quantity)
        elif args.command == "verify":
            result = v010.verify_run(service, args.run_id)
        elif args.command == "export":
            result = v010.run_package(service, args.run_id, workspace_id=args.output)
        else:
            raise Fault("NOT_AUTHORIZED")
        print(json.dumps(v010.response(operation, data=result), sort_keys=True))
        return 0 if result.get("ok", True) else 1
    except (ValueError, OSError) as exc:
        print(json.dumps(v010.response(operation, error={"code": str(exc), "type": type(exc).__name__}), sort_keys=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
