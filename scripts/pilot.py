"""Configure the pilot and read a public input through its normal MCP interface."""
import argparse
import asyncio
import hashlib
from importlib import resources
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import sys

CASES = {
    "DSHAPE": "9debab289215fe57eb09d8edf8c9c1db73b29f3a3c1d6d652b5cc69e8e5c46ca",
    "HELIOTRON": "c78efb66ce87c6c7d4a98555417a3306935a5d824bf857a351b329709a164872",
}


def save(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def server_args(root):
    args = [str(root/"venv/bin/python"), "-I", "-m", "mcp_adapter.v010_server",
            "--database", str(root/"state/tasks.sqlite"), "--policy", str(root/"state/policy.json"),
            "--backend-policy", str(root/"state/backend.json"), "--workspace", str(root/"state/workspace")]
    gate_file = root/"state/public-gate.json"
    if gate_file.is_file():
        args.extend(["--native-protocol-id", "public-classic-engineering-v1",
                     "--native-protocol-file", str(gate_file)])
    return args


def client_config(root, host=None, distro=None):
    args = server_args(root)
    if host:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", host):
            raise SystemExit("Use an existing SSH config host alias.")
        args = ["/usr/bin/ssh", "-T", "-o", "BatchMode=yes", host, shlex.join(args)]
    elif distro:
        if distro.startswith("-") or any(ord(c) < 32 for c in distro):
            raise SystemExit("Use the exact distribution name listed by wsl.exe --list --verbose.")
        args = ["wsl.exe", "-d", distro, "--exec", *args]
    return {"command": args[0], "args": args[1:]}


def initialize(root):
    state = root/"state"
    state.mkdir(mode=0o700)
    (state/"workspace").mkdir(mode=0o700)
    gate = resources.files("task_service").joinpath("public_gate.json").read_bytes()
    (state/"public-gate.json").write_bytes(gate)
    save(state/"policy.json", dict(version=1, enabled=True, allow_write=True, allow_submit=False,
                                  allow_execute=False, max_runs=0, allowed_fixtures=[],
                                  allowed_gate_sha256=[hashlib.sha256(gate).hexdigest()]))
    save(state/"backend.json", {})
    save(root/"mcp-client.json", {"mcpServers": {"ai-native-desc": client_config(root, None)}})
    print("Local MCP configuration:", root/"mcp-client.json")
    print("Private research state:", state)


async def read_case(root, case, receipt):
    from importlib import metadata, resources
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    if receipt.exists():
        raise SystemExit("Select a new receipt path.")
    async with stdio_client(StdioServerParameters(**client_config(root, None))) as streams:
        async with ClientSession(*streams) as session:
            init = await session.initialize()
            tools = sorted(x.name for x in (await session.list_tools()).tools)
            imported = (await session.call_tool("import_task", {"case_id": case})).structuredContent
            if not imported or not imported.get("ok"):
                raise SystemExit(f"Import failed: {imported}")
            ident = imported["data"]["task_id"]
            inspected = (await session.call_tool("inspect_task", {"task_id": ident})).structuredContent
            if not inspected or not inspected.get("ok"):
                raise SystemExit(f"Readback failed: {inspected}")
    entry, view = imported["data"], inspected["data"]
    spec = view["body"]["spec"]
    flux = spec["native_candidate"]["Psi"]
    if not (entry["raw_sha256"] == spec["raw_sha256"] == CASES[case]
            and entry["physics_sha256"] == view["sha256"] and entry["executable"] is False
            and spec["raw_import"]["solve_called"] is False and "inspect_task" in tools and "import_task" in tools):
        raise SystemExit("Receipt integrity or default capabilities check failed.")
    with sqlite3.connect((root/"state/tasks.sqlite").as_uri() + "?mode=ro", uri=True) as db:
        runs = db.execute("select count(*) from runs").fetchone()[0]
        desc_runs = db.execute("select count(*) from desc_runs").fetchone()[0]
    built = json.loads(resources.files("task_service").joinpath("candidate_build.json").read_text())
    save(receipt, dict(schema="public-pilot-readback/v1", version=metadata.version("ai-native-desc"),
                       source_sha=built["source_sha"], protocol=init.protocolVersion, tools=tools, case=case,
                       magnetic_flux_Wb=flux, registered=imported, inspected=inspected,
                       runs=runs, desc_runs=desc_runs, scientific_validation="not_evaluated"))
    print(f"{case}: {flux} Wb, SHA-256 {entry['raw_sha256']}, workspace runs={desc_runs}; receipt {receipt}")


class PilotError(Exception):
    """An expected refusal or non-terminal state reported by the service."""


def pilot_errors(error):
    if isinstance(error, BaseExceptionGroup):
        return [message for child in error.exceptions for message in pilot_errors(child)]
    return [str(error)]


async def solve_client(root, args):
    """Use the same public stdio tools as a researcher's Agent."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    if args.receipt.exists():
        raise SystemExit("Select a new receipt path.")
    async with stdio_client(StdioServerParameters(**client_config(root))) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()

            async def call(tool, **arguments):
                message = await session.call_tool(tool, arguments)
                reply = message.structuredContent
                if not reply or not reply.get("ok"):
                    save(args.receipt, {"operation": tool, "ok": False, "response": reply or str(message.content)})
                    raise PilotError(f"{tool} refused; see {args.receipt}: {reply or message.content}")
                return reply["data"]

            if args.command == "preview":
                raw = args.input.read_bytes()
                plan = json.loads(args.plan.read_bytes())
                result = await call("register_native_input", source_json=raw.decode("utf-8"),
                                    source_sha256=hashlib.sha256(raw).hexdigest(),
                                    units="SI", closure="fixed_iota", plan=plan)
                checked = await call("prepare_desc_plan", task_id=result["task_id"], plan=plan)
                if (result["plan_sha256"], result["physics_sha256"]) != (checked["plan_sha256"], checked["physics_sha256"]):
                    raise SystemExit("Plan and registration receipts disagree.")
                result["prepared"] = checked
                print("Input registered; review required:", result["task_id"], result["gate_id"])
            elif args.command == "submit":
                preview = json.loads(args.preview.read_bytes())
                request = {"task_id": preview["task_id"], "gate_id": preview["gate_id"],
                           "request_id": args.request_id}
                result = await call("submit_solve", request=request, plan=preview["plan"])
                print("Run:", result["id"], "state:", result["state"])
            else:
                status = await call("inspect_run", run_id=args.run_id)
                state = status["status"]["state"]
                if state not in ("completed", "failed"):
                    raise PilotError(f"Run {args.run_id}: {state}. Recheck this run_id before exporting.")
                quantities = {}
                for quantity in ("artifacts", "logs", "resources"):
                    quantities[quantity] = await call("read_results", run_id=args.run_id, quantity=quantity)
                science = await call("verify_run", run_id=args.run_id, action="status")
                exported = await call("run_package", action="export", run_id=args.run_id,
                                      workspace_id=args.workspace_id)
                integrity = await call("run_package", action="verify", workspace_id=args.workspace_id)
                if not integrity["integrity_verified"]:
                    raise SystemExit(f"Package integrity check failed: {integrity}")
                result = {"run_id": args.run_id, "state": state, "status": status,
                          "results": quantities, "verification": science, "export": exported,
                          "package_verification": integrity}
                print("Run:", args.run_id, "state:", state, "package:", root/"state/workspace"/args.workspace_id)
    save(args.receipt, result)


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    subs = p.add_subparsers(dest="command", required=True)
    for name in ("init", "config", "smoke", "preview", "submit", "collect"):
        parser = subs.add_parser(name)
        parser.add_argument("install_dir", type=Path)
        if name == "config":
            route = parser.add_mutually_exclusive_group()
            route.add_argument("--ssh-alias", help="Client-side SSH config host alias")
            route.add_argument("--wsl-distro", help="Exact installed distribution name for a Windows-native client")
            parser.add_argument("--dsh", action="store_true", help="Print a DSH cordis.patch.yml fragment")
        if name in {"preview", "submit", "collect"}:
            parser.add_argument("--receipt", type=Path, required=True)
        if name == "preview":
            parser.add_argument("--input", type=Path, required=True)
            parser.add_argument("--plan", type=Path, required=True)
        if name == "submit":
            parser.add_argument("--preview", type=Path, required=True)
            parser.add_argument("--request-id", required=True)
        if name == "collect":
            parser.add_argument("--run-id", required=True)
            parser.add_argument("--workspace-id", required=True)
        if name == "smoke":
            parser.add_argument("--case", choices=CASES, default="DSHAPE")
            parser.add_argument("--receipt", required=True, type=Path)
    args = p.parse_args()
    root = args.install_dir.resolve(strict=True)
    if args.command == "init":
        initialize(root)
    elif args.command == "config":
        server = client_config(root, args.ssh_alias, args.wsl_distro)
        if args.dsh:
            config = [{"insert": [{"id": "ai-native-desc-public-mcp", "name": "@deepseek-ai/dsh-mcp-client",
                      "config": dict(server, serverName="ai-native-desc", transport="stdio",
                                     failOnStartupError=True, startupTimeoutMs=45000)}]}]
        else:
            config = {"mcpServers": {"ai-native-desc": server}}
        print(json.dumps(config, indent=2))
    elif args.command == "smoke":
        asyncio.run(read_case(root, args.case, args.receipt))
    else:
        try:
            asyncio.run(solve_client(root, args))
        except* PilotError as errors:
            raise SystemExit("\n".join(pilot_errors(errors))) from None


if __name__ == "__main__":
    main()
