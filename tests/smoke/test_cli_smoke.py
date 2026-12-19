"""Smoke tests for bin/iwq CLI end-to-end invocation."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
IWQ_BIN = str(ROOT / "bin" / "iwq")


class CliSmokeTest(unittest.TestCase):
    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [IWQ_BIN, *args],
            cwd=str(ROOT),
            text=True,
            capture_output=True,
            check=False,
        )

    def test_cli_lifecycle_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "smoke.db")
            r_init = self._run("init", "--db", db, "--json")
            self.assertEqual(r_init.returncode, 0, r_init.stderr)

            r_enq = self._run(
                "enqueue",
                "--db",
                db,
                "--title",
                "Smoke Tool",
                "--spec",
                "Build a tiny CLI.",
                "--priority",
                "75",
                "--json",
            )
            self.assertEqual(r_enq.returncode, 0, r_enq.stderr)
            idea_id = json.loads(r_enq.stdout)["idea"]["idea_id"]

            r_claim = self._run("claim", "--db", db, "--worker", "smoke-w1", "--json")
            self.assertEqual(r_claim.returncode, 0, r_claim.stderr)
            claim = json.loads(r_claim.stdout)
            self.assertTrue(claim["claimed"])
            epoch = str(claim["lease_epoch"])

            r_hb = self._run(
                "heartbeat",
                idea_id,
                "--db",
                db,
                "--worker",
                "smoke-w1",
                "--epoch",
                epoch,
                "--status",
                "building",
                "--json",
            )
            self.assertEqual(r_hb.returncode, 0, r_hb.stderr)

            r_comp = self._run(
                "complete",
                idea_id,
                "--db",
                db,
                "--worker",
                "smoke-w1",
                "--epoch",
                epoch,
                "--result-json",
                '{"verify_passed":true}',
                "--json",
            )
            self.assertEqual(r_comp.returncode, 0, r_comp.stderr)
            self.assertEqual(json.loads(r_comp.stdout)["idea"]["status"], "completed")

            r_doc = self._run("doctor", "--db", db, "--json")
            self.assertEqual(r_doc.returncode, 0, r_doc.stderr)
            self.assertEqual(json.loads(r_doc.stdout)["journal_mode"], "wal")


if __name__ == "__main__":
    unittest.main()
