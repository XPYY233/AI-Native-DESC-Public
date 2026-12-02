#!/usr/bin/env bash
# Install a verified public release in a new directory owned by the researcher.
set -euo pipefail
umask 077
if [[ $# != 2 ]]; then
  echo "Usage: bash scripts/install-pilot.sh ASSET_DIRECTORY NEW_INSTALL_DIRECTORY" >&2
  exit 2
fi
src=$(cd "$(dirname "$0")/.." && pwd -P)
assets=$(cd "$1" && pwd -P)
target=$2
[[ "$(uname -sm)" == 'Linux x86_64' ]] || { echo 'Use Linux x86_64 or WSL2 x86_64.' >&2; exit 1; }
python3.12 -I -c 'import sys; assert sys.version_info[:2] == (3,12)'
commit=$(git -C "$src" rev-parse 'v0.1.1^{commit}')
[[ "$commit" == "$(git -C "$src" rev-parse HEAD)" ]] || { echo 'Check out v0.1.1 before installing.' >&2; exit 1; }
wheel=ai_native_desc-0.1.1-py3-none-any.whl
deps=desc-pilot-deps-cp312-linux-x86_64
(cd "$assets" && sha256sum --strict --check SHA256SUMS)
python3.12 -I - "$assets" "$commit" "$wheel" "$deps.tar.gz" <<'PY'
import hashlib, json, re, sys
from pathlib import Path
assets, commit, wheel, deps = sys.argv[1:]
root = Path(assets)
listed = {m[1] for s in (root/"SHA256SUMS").read_text().splitlines()
          if (m := re.fullmatch(r"[a-f0-9]{64} [ *]([A-Za-z0-9._-]+)", s))}
if not {wheel, deps, "release-manifest.json"} <= listed:
    raise SystemExit("Missing release checksum entry.")
manifest = json.loads((root/"release-manifest.json").read_text())
if (manifest.get("source_sha") != commit or manifest["wheel"]["filename"] != wheel
    or manifest["wheel"]["sha256"] != hashlib.sha256((root/wheel).read_bytes()).hexdigest()):
    raise SystemExit("Expected the wheel and manifest that match the v0.1.1 tag.")
PY
mkdir -m 700 -- "$target"
target=$(cd "$target" && pwd -P)
python3.12 -I - "$assets/$deps.tar.gz" "$target" <<'PY'
import sys, tarfile
with tarfile.open(sys.argv[1], "r:gz") as a:
    a.extractall(sys.argv[2], filter="data")
PY
(cd "$target/$deps" && sha256sum --strict --check SHA256SUMS)
cmp -- "$src/requirements-pilot-cp312-linux-x86_64.txt" "$target/$deps/requirements-third-party-hashed.txt"
python3.12 -m venv "$target/venv"
python="$target/venv/bin/python"
"$python" -I -m pip install --no-index --no-cache-dir --find-links "$target/$deps/wheelhouse" --require-hashes -r "$target/$deps/requirements-third-party-hashed.txt"
"$python" -I -m pip install --no-index --no-cache-dir --no-deps "$assets/$wheel"
"$python" -I -m pip check
"$python" -I - "$commit" <<'PY'
import json, sys
from importlib import metadata, resources
if metadata.version("ai-native-desc") != "0.1.1":
    raise SystemExit("Unexpected installed distribution.")
record = json.loads(resources.files("task_service").joinpath("candidate_build.json").read_text())
if record["source_sha"] != sys.argv[1]:
    raise SystemExit("Installed source identity differs from the release tag.")
PY
"$python" -I "$src/scripts/pilot.py" init "$target"
