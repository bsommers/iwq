"""Smoke tests for bin/iwq CLI end-to-end invocation."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
IWQ_BIN = str(ROOT / "bin" / "iwq")
IWQ_TUI_BIN = str(ROOT / "bin" / "iwq-tui")
IWQ_GUI_BIN = str(ROOT / "bin" / "iwq-gui")


class CliSmokeTest(unittest.TestCase):
    def _run(self, *args: str, bin_path: str = IWQ_BIN) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [bin_path, *args],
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

    def test_cli_add_and_ingest_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db = str(tmp_dir / "add_ingest.db")

            r_init = self._run("init", "--db", db, "--json")
            self.assertEqual(r_init.returncode, 0, r_init.stderr)

            r_add = self._run(
                "add",
                "Quick Add Smoke",
                "--db",
                db,
                "--spec",
                "Quick spec body",
                "--priority",
                "70",
                "--tag",
                "smoke",
                "--cap",
                "local",
                "--json",
            )
            self.assertEqual(r_add.returncode, 0, r_add.stderr)
            added = json.loads(r_add.stdout)["idea"]
            self.assertEqual(added["title"], "Quick Add Smoke")
            self.assertEqual(added["priority"], 70)
            self.assertEqual(added["tags"], ["smoke"])

            md_file = tmp_dir / "idea.md"
            md_file.write_text(
                "---\ntitle: Ingested Smoke Idea\npriority: 80\ntags: [md, smoke]\n---\n\nIngested spec.\n",
                encoding="utf-8",
            )
            r_ing = self._run("ingest", str(md_file), "--db", db, "--json")
            self.assertEqual(r_ing.returncode, 0, r_ing.stderr)
            ing_out = json.loads(r_ing.stdout)
            self.assertEqual(ing_out["count"], 1)
            self.assertEqual(ing_out["ingested"][0]["title"], "Ingested Smoke Idea")

    def test_tui_and_gui_help_smoke(self) -> None:
        for bin_path, expected_prog in ((IWQ_TUI_BIN, "iwq-tui"), (IWQ_GUI_BIN, "iwq-gui")):
            with self.subTest(bin_path=bin_path):
                res = self._run("--help", bin_path=bin_path)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn(expected_prog, res.stdout)


if __name__ == "__main__":
    unittest.main()
