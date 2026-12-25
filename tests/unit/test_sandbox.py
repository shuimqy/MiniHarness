"""沙箱生命周期、账本约束和策略不依赖 Windows 的回归测试。"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.security.sandbox.ledger import PermissionLedger
from harness.security.sandbox.policy import SandboxPolicy
from harness.security.sandbox.session import Phase, SandboxSession


class SandboxTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "sandbox"

    def test_state_machine_and_closed_session(self):
        with PermissionLedger.locked(self.home) as ledger:
            session = SandboxSession.create(ledger)
            with self.assertRaises(RuntimeError):
                session.move(Phase.RUNNING)
            session.move(Phase.READY)
            session.move(Phase.RUNNING)
            session.move(Phase.CLEANING)
            session.move(Phase.RECOVERY_REQUIRED, "busy")
            session.move(Phase.CLEANING)
            session.move(Phase.CLOSED)
            self.assertEqual(ledger.unfinished(), [])
            with self.assertRaises(RuntimeError):
                session.move(Phase.READY)

    def test_pending_grant_survives_restart_and_prevents_close(self):
        with PermissionLedger.locked(self.home) as ledger:
            session = SandboxSession.create(ledger)
            ledger.intent(session.id, "example", "file-id")
        with PermissionLedger.locked(self.home) as ledger:
            row, = ledger.unfinished()
            session = SandboxSession(ledger, row["id"], Phase(row["phase"]))
            session.move(Phase.CLEANING)
            with self.assertRaises(RuntimeError):
                session.move(Phase.CLOSED)
            with self.assertRaises(RuntimeError):
                ledger.mark(session.id, "example", "REVOKED")
            ledger.mark(session.id, "example", "REVOKING")
            ledger.mark(session.id, "example", "REVOKED")
            session.move(Phase.CLOSED)

    def test_sensitive_files_and_ledger_excluded(self):
        self.home.mkdir()
        (self.home / "ledger.sqlite3").touch()
        (self.root / ".env").touch()
        (self.root / "source").touch()
        policy = SandboxPolicy()
        for names in ([".env"], ["sandbox/ledger.sqlite3"], ["source", "source"], ["."]):
            with self.assertRaises(ValueError):
                policy.inputs(self.root, names, self.home)

    def test_policy_forbids_network_and_secret_inheritance(self):
        with self.assertRaises(ValueError):
            SandboxPolicy(network=True)
        with patch.dict(os.environ, DEEPSEEK_API_KEY="canary", HARNESS_LOCAL_TOKEN="canary"):
            env = SandboxPolicy().environment(self.root, self.home, self.root)
            self.assertNotIn("canary", env.values())
