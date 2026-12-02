#!/usr/bin/env bash
# Provision a separate CPU solver environment, or check an existing one.
set -euo pipefail
umask 077
upstream=3c39221323e16fb19c9f843067c3a170628ad517
lock="$(cd "$(dirname "$0")/.." && pwd -P)/requirements-solver-cp312-linux-x86_64.txt"
test "$(uname -sm)" = "Linux x86_64" || { echo "Use Linux x86_64 or a WSL2 x86_64 backend." >&2; exit 1; }
if [[ ! -r /sys/fs/cgroup/cgroup.controllers ]]; then
    echo 'The solver requires cgroup v2.' >&2
    exit 1
fi
# SSH sessions can lack XDG_RUNTIME_DIR even when a user manager is available.
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
systemctl --user show --property=ControlGroup >/dev/null
if [[ $# == 3 && $1 == --check ]]; then
    python=$2
    source_dir=$3
elif [[ $# == 1 && $1 == /* ]]; then
    mkdir -m 700 -- "$1"
    root=$(cd "$1" && pwd -P)
    source_dir="$root/source"
    python="$root/venv/bin/python"
    git clone --depth 1 --branch v0.17.4 https://github.com/PlasmaControl/DESC.git "$source_dir"
    test "$(git -C "$source_dir" rev-parse HEAD)" = "$upstream"
    python3.12 -m venv "$root/venv"
    "$python" -I -m pip install --index-url https://pypi.org/simple --requirement "$lock"
else
    echo 'Usage: bash scripts/install-solver.sh NEW_ABSOLUTE_DIRECTORY | --check ABSOLUTE_PYTHON ABSOLUTE_SOURCE' >&2
    exit 2
fi
[[ "$python" == /* && "$source_dir" == /* && -x "$python" ]]
test "$(git -C "$source_dir" rev-parse HEAD)" = "$upstream"
test -z "$(git -C "$source_dir" status --porcelain)"
"$python" -I -m pip check
JAX_PLATFORMS=cpu JAX_ENABLE_X64=true "$python" -I - "$source_dir" "$lock" <<'PY'
from importlib.metadata import version
from pathlib import Path
import sys

if sys.version_info[:2] != (3, 12):
    raise SystemExit("The published solver requires CPython 3.12")
source = Path(sys.argv[1]).resolve()
for row in Path(sys.argv[2]).read_text().splitlines():
    name, expected = row.split("==")
    if version(name) != expected:
        raise SystemExit(f"Backend dependency mismatch for {name}: expected {expected}")
sys.path.insert(0, str(source))
import desc
from desc.equilibrium import Equilibrium
if Path(desc.__file__).resolve() != source / "desc/__init__.py" or desc.__version__ != "0.17.4":
    raise SystemExit("Backend source and version mismatch")
print("Backend ready. Original DESC", desc.__version__, "JAX", version("jax"))
print("Backend Python:", sys.executable)
print("Backend source:", source)
PY
