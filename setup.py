"""Attach the exact public source identity and hashes to the installed distribution."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

from setuptools import setup
from setuptools.command.build_py import build_py

ROOT = Path(__file__).resolve().parent
PACKAGES = ("task_service", "desc_execution", "desc_observation", "native_tools", "mcp_adapter")


class BuildWithIdentity(build_py):
    def run(self):
        super().run()
        revision = (ROOT / "source-revision.txt").read_text().strip()
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
            subprocess.run(["git", "diff", "--quiet", "HEAD", "--", *PACKAGES, "setup.py", "pyproject.toml"],
                           cwd=ROOT, check=True)
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("The build needs a public Git revision or a tagged source archive")
        output = Path(self.build_lib)
        manifest = output / "task_service" / "candidate_build.json"
        hashes = {}
        for name in PACKAGES:
            for file in sorted((output / name).rglob("*")):
                if file.is_file() and file != manifest and "__pycache__" not in file.parts:
                    key = file.relative_to(output).as_posix()
                    hashes[key] = hashlib.sha256(file.read_bytes()).hexdigest()
        manifest.write_text(json.dumps({"source_sha": revision, "source_files_sha256": hashes,
                                        "scientific_backend_bundled": False}, indent=2) + "\n")


setup(cmdclass={"build_py": BuildWithIdentity})
