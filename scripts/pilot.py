"""Configure the pilot and read a public input through its normal MCP interface."""
import argparse
import asyncio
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
    return [str(root/"venv/bin/python"), "-I", "-m", "mcp_adapter.v010_server",
            "--database", str(root/"state/tasks.sqlite"), "--policy", str(root/"state/policy.json"),
            "--backend-policy", str(root/"state/backend.json"), "--workspace", str(root/"state/workspace")]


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
    save(state/"policy.json", dict(version=1, enabled=True, allow_write=True, allow_submit=False,
                                  allow_execute=False, max_runs=0, allowed_fixtures=[], allowed_gate_sha256=[]))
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
            and spec["raw_import"]["solve_called"] is False and len(tools) == 8):
        raise SystemExit("Receipt integrity or default capabilities check failed.")
    with sqlite3.connect((root/"state/tasks.sqlite").as_uri() + "?mode=ro", uri=True) as db:
        runs = db.execute("select count(*) from runs").fetchone()[0]
        desc_runs = db.execute("select count(*) from desc_runs").fetchone()[0]
    if runs or desc_runs:
        raise SystemExit("Expected a pilot workspace with no runs.")
    built = json.loads(resources.files("task_service").joinpath("candidate_build.json").read_text())
    save(receipt, dict(schema="public-pilot-readback/v1", version=metadata.version("ai-native-desc"),
                       source_sha=built["source_sha"], protocol=init.protocolVersion, tools=tools, case=case,
                       magnetic_flux_Wb=flux, registered=imported, inspected=inspected,
                       runs=runs, desc_runs=desc_runs, scientific_validation="not_evaluated"))
    print(f"{case}: {flux} Wb, SHA-256 {entry['raw_sha256']}, runs=0; receipt {receipt}")


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    subs = p.add_subparsers(dest="command", required=True)
    for name in ("init", "config", "smoke"):
        parser = subs.add_parser(name)
        parser.add_argument("install_dir", type=Path)
        if name == "config":
            route = parser.add_mutually_exclusive_group()
            route.add_argument("--ssh-alias", help="Client-side SSH config host alias")
            route.add_argument("--wsl-distro", help="Exact installed distribution name for a Windows-native client")
            parser.add_argument("--dsh", action="store_true", help="Print a DSH cordis.patch.yml fragment")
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
    else:
        asyncio.run(read_case(root, args.case, args.receipt))


if __name__ == "__main__":
    main()
