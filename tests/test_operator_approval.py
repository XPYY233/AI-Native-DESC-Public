import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from desc_execution import authorization, operator
from desc_execution.service import DescService
from task_service.native_input import configure_gate, register
from task_service.service import Fault


class OperatorApprovalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.examples = Path(__file__).resolve().parents[1] / "examples"
        self.plan = json.loads((self.examples / "dshape-plan.json").read_text())
        protocol = b"test protocol, engineering only"
        policy = dict(version=1, enabled=True, allow_write=True, allow_submit=False,
                      allow_execute=False, max_runs=0, allowed_fixtures=[],
                      allowed_gate_sha256=[hashlib.sha256(protocol).hexdigest()])
        operator.private_json(self.root / "policy.json", policy)
        operator.private_json(self.root / "backend.json", {})
        self.service = DescService(self.root / "tasks.sqlite", self.root / "policy.json", self.root / "backend.json")
        gate = configure_gate(self.service, "test", protocol)
        original = (self.examples / "dshape-physics.json").read_text()
        task = register(self.service, gate, original, hashlib.sha256(original.encode()).hexdigest(),
                        self.plan, "SI", "fixed_iota")
        self.request = dict(task_id=task["task_id"], gate_id=gate[0], request_id="sample-a")
        for target, value in [
                (patch.object(operator, "resolve_source"), "/pinned-source"),
                (patch.object(operator, "project_source_sha"), "a" * 40),
                (patch.object(operator, "execution_code_hashes"), {"desc_execution/worker.py": "f" * 64}),
                (patch.object(authorization, "interpreter_identity"),
                 {"required_versions": {"desc-opt": "0.17.4", "jax": "test", "jaxlib": "test", "numpy": "test"},
                  "installed_sha256": "e" * 64})]:
            target.start().return_value = value
            self.addCleanup(target.stop)

    def preview(self, request=None):
        return operator.review_solve(self.service, request or self.request, self.plan, "/pinned-source", "/venv/python", 512)

    def test_review_then_approval_and_same_request_replay(self):
        preview = self.preview()
        with self.assertRaisesRegex(Fault, "NOT_AUTHORIZED"):
            self.service._policy("submit")
        fp = preview["review_sha256"]
        self.assertFalse(preview["approved"])
        self.assertEqual(fp, self.preview()["review_sha256"])
        receipt = operator.approve_review(self.service, fp)
        self.assertFalse(receipt["submitted"])
        self.assertEqual(hashlib.sha256(Path(receipt["archived_card"]).read_bytes()).hexdigest(), receipt["approval_sha256"])
        policy = self.service._policy("submit")
        self.assertEqual((policy["allowed_fixtures"], policy["max_runs"]), ([], 1))
        backend = json.loads(self.service.backend_policy.read_text())
        card = authorization.read_card(backend)
        self.assertEqual(card["request_ids"], ["sample-a"])
        self.assertEqual(card["project_sha"], preview["project_sha"])
        self.assertEqual(card["candidate_sha256"], preview["candidate_sha256"])
        authorization.check_request_binding(card, self.request)
        with self.assertRaisesRegex(Fault, "RUN_CARD_REQUEST_CHANGED"):
            authorization.check_request_binding(card, {**self.request, "task_id": "equal-physics-other-origin"})
        self.assertEqual(receipt, operator.approve_review(self.service, fp))
        with self.service._db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM desc_runs").fetchone()[0], 0)

    def test_stale_project_or_tampered_review_fails_before_grant(self):
        fp = self.preview()["review_sha256"]
        with patch.object(operator, "project_source_sha", return_value="b" * 40):
            with self.assertRaisesRegex(Fault, "STALE_REVIEW"):
                operator.approve_review(self.service, fp)
        path = self.root / "reviews" / (fp + ".json")
        altered = json.loads(path.read_text())
        altered["resources"]["memory_bytes"] *= 2
        operator.private_json(path, altered)
        with self.assertRaisesRegex(Fault, "REVIEW_INTEGRITY"):
            operator.approve_review(self.service, fp)
        self.assertFalse(self.service._policy()["allow_submit"])

    def test_unresolved_previous_run_blocks_rotation(self):
        first = self.preview()
        operator.approve_review(self.service, first["review_sha256"])
        old_backend = self.service.backend_policy.read_bytes()
        with self.service._db() as db:
            db.execute("INSERT INTO desc_runs VALUES (?,?,?,?,?,?,?)",
                       ("unfinished", "sample-a", "{}", "unused", "unknown", None, None))
        new = self.preview({**self.request, "request_id": "sample-b"})
        with self.assertRaisesRegex(Fault, "ACTIVE_OR_UNRECONCILED_RUN"):
            operator.approve_review(self.service, new["review_sha256"])
        self.assertEqual(self.service.backend_policy.read_bytes(), old_backend)
        with self.service._db() as db:
            db.execute("UPDATE desc_runs SET state='failed' WHERE id='unfinished'")
        operator.approve_review(self.service, new["review_sha256"])
        self.assertEqual(self.service._policy()["max_runs"], 2)
        card = authorization.read_card(json.loads(self.service.backend_policy.read_text()))
        self.assertEqual(card["request_ids"], ["sample-b"])
        self.assertEqual(card["request"], new["request"])

    def test_raw_and_historical_inputs_remain_readonly(self):
        for kind, fmt, code in [("physical-input", "desc-raw-import-only/v1", "IMPORT_ONLY_NOT_EXECUTABLE"),
                                ("historical-result", "opaque", "HISTORY_VIEW_ONLY")]:
            task_id = "test-" + kind
            self.service.put(task_id, "physics", {"source_kind": kind, "spec": {"format": fmt}})
            with self.assertRaisesRegex(Fault, code):
                self.preview({**self.request, "task_id": task_id})
