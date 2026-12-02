import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from task_service.run_package import export_snapshot, verify_package


class EquilibriumExport(unittest.TestCase):
    def test_result_matches_both_the_file_and_the_original_receipt(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run = root / "desc-test"
            run.mkdir()
            payload = b"engineering test data"
            (run / "result.h5").write_bytes(payload)
            sha = hashlib.sha256(payload).hexdigest()
            snapshot = {"run": {"id": run.name, "state": "completed"},
                        "receipts": {"worker": {"result_sha256": sha}},
                        "artifacts": {"result": {"available": True, "sha256": sha, "expected_sha256": sha,
                                                 "bytes": len(payload)}}}
            export_snapshot(snapshot, root / "output", result_directory=run)
            self.assertTrue(verify_package(root / "output")["valid"])
            (root / "output/result.h5").write_bytes(b"changed")
            self.assertFalse(verify_package(root / "output")["valid"])
            (run / "result.h5").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                export_snapshot(snapshot, root / "partial", result_directory=run)
            self.assertFalse((root / "partial/manifest.json").exists())

    def test_older_evidence_package_still_verifies(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp).resolve() / "output"
            export_snapshot({"run": {"id": "fixture"}}, target)
            self.assertTrue(verify_package(target)["valid"])
