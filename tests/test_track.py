"""Private temporary campaigns, including real simultaneous CLI calls."""
import csv
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "track.py"
HEADER = (ROOT / "templates" / "campaign" / "applications.csv").read_text().strip().split(",")
CV = "cv/An Example.pdf"


class TrackerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.csv = self.folder / "applications.csv"
        self.state = self.folder / "STATE.md"
        self.state.write_text("STATUS: APPLYING\n")
        (self.folder / "cv").mkdir()
        (self.folder / CV).write_bytes(b"synthetic CV")

    def invoke(self, *args):
        process = subprocess.run(
            [sys.executable, str(SCRIPT), *args], cwd=self.folder, capture_output=True,
            text=True, timeout=20, env={**os.environ, "HOME": str(self.folder), "JOBS_TZ": "UTC"},
        )
        self.assertNotIn("Traceback", process.stderr)
        self.assertTrue(process.stdout, process.stderr)
        return process.returncode, json.loads(process.stdout)

    def cli(self, *args, error=False):
        code, result = self.invoke(*args)
        if error:
            self.assertNotEqual(code, 0, (args, result))
            self.assertIn("error", result)
        else:
            self.assertEqual(code, 0, (args, result))
        return result

    def add(self, company="Acme", *args):
        return self.cli("add", "--company", company, "--role", "Support", *args)["id"]

    def fixture(self, rows, header=HEADER):
        with self.csv.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=header)
            writer.writeheader()
            writer.writerows(rows)

    def test_racing_inserts_and_take(self):
        def add(i):
            return self.cli("add", "--company", str(i), "--role", "Support", "--url",
                            f"https://careers.example/view?jk=300&utm_source={i}")
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows = list(pool.map(add, range(8)))
            self.assertEqual(sum("id" in r for r in rows), 1)
            self.assertEqual(sum(r.get("duplicate") == "A1" for r in rows), 7)
            self.assertEqual(self.add("Different", "--url", "https://careers.example/view?jk=301"), "A2")
            claims = list(pool.map(lambda i: self.cli("take", "--by", str(i)), range(8)))
        self.assertCountEqual([c["id"] for c in claims if c], ["A1", "A2"])
        self.assertEqual(self.cli("next"), [])

    def test_racing_final_click(self):
        self.add()
        self.cli("take", "--by", "lead")
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: self.invoke("begin", "A1", "--by", "lead", "--cv", CV), range(6)))
        allowed = [r for code, r in results if code == 0]
        self.assertEqual(len(allowed), 1)
        self.assertEqual(allowed[0]["status"], "SUBMITTING")
        self.assertEqual(allowed[0]["cv"], CV)
        self.assertEqual(allowed[0]["cv_sha256"], hashlib.sha256(b"synthetic CV").hexdigest())
        self.assertEqual(self.cli("recover"), {"recovered": [], "uncertain": ["A1"]})
        self.assertIsNone(self.cli("take", "--by", "next"))

    def test_claim_owner_and_proof(self):
        self.add()
        self.add("New")
        self.cli("take", error=True)
        self.cli("take", "--by", "bad]name", error=True)
        self.assertEqual(self.cli("take", "--by", "agent-1")["id"], "A1")
        self.cli("claim", "A1", "--by", "agent-1")
        self.cli("claim", "A1", "--by", "other", error=True)
        self.cli("set", "A1", "SKIPPED", error=True)
        self.cli("set", "A1", "FAILED", "--by", "other", error=True)
        self.cli("set", "A1", "SUBMITTED", "--by", "agent-1", "--confirmation", "OK", error=True)
        self.cli("begin", "A1", "--by", "agent-1", "--cv", "missing.pdf", error=True)
        self.cli("begin", "A1", "--by", "other", "--cv", CV, error=True)
        self.cli("begin", "A1", "--by", "agent-1", "--cv", CV)
        self.cli("set", "A1", "SUBMITTED", "--by", "agent-1", "--confirmation", "   ", error=True)
        self.cli("set", "A1", "SUBMITTED", "--by", "other", "--confirmation", "receipt", error=True)
        self.cli("set", "A1", "SUBMITTED", "--by", "agent-1", "--confirmation", "receipt")
        row = self.cli("show", "A1")
        self.assertTrue(row["applied"])
        self.assertFalse(row["worker"])
        self.assertEqual(row["confirmation"], "receipt")
        self.assertEqual(row["cv"], CV)
        self.assertEqual(self.cli("today")["submitted_today"], 1)
        self.cli("set", "A1", "BOUNCED", "--note", "undelivered")
        self.assertEqual(self.cli("today")["submitted_today"], 0)
        self.assertEqual(self.cli("stats")["submitted_ever"], 0)
        self.cli("claim", "A1", "--by", "lead", error=True)

    def test_tailored_cv_needs_matching_manifest_and_job(self):
        self.add()
        self.add("New")
        self.cli("take", "--by", "lead")
        self.cli("take", "--by", "two")
        folder = self.folder / "cv" / "A1"
        folder.mkdir()
        path = folder / "CV.pdf"
        path.write_bytes(b"synthetic tailored CV")
        manifest = {"application": "A1", "sha256": {"CV.pdf": hashlib.sha256(path.read_bytes()).hexdigest()}}
        self.cli("begin", "A1", "--by", "lead", "--cv", str(path), error=True)
        (folder / "manifest.json").write_text(json.dumps(manifest))
        self.cli("begin", "A2", "--by", "two", "--cv", str(path), error=True)
        path.write_bytes(b"different document")
        self.cli("begin", "A1", "--by", "lead", "--cv", str(path), error=True)
        path.unlink()
        path.symlink_to(self.folder / CV)
        self.cli("begin", "A1", "--by", "lead", "--cv", str(path), error=True)
        path.unlink()
        path.write_bytes(b"synthetic tailored CV")
        result = self.cli("begin", "A1", "--by", "lead", "--cv", str(path))
        self.assertEqual(result["cv_sha256"], manifest["sha256"]["CV.pdf"])

    def test_sent_rows_cannot_be_requeued_even_with_force(self):
        self.cli("add", "--company", "Example", "--role", "Driver", "--status", "SUBMITTED", error=True)
        self.add("Acme", "--status", "SUBMITTED", "--confirmation", "message 331")
        self.assertEqual(self.cli("stats")["submitted_ever"], 1)
        self.assertEqual(self.cli("today")["submitted_today"], 0)
        for status in ("SKIPPED", "FAILED", "QUEUED", "WORKING", "WAITING", "SUBMITTING"):
            self.cli("set", "A1", status, "--note", "ASK: why?", "--force", error=True)
        self.cli("set", "A1", "INTERVIEW")
        self.cli("set", "A1", "FAILED", error=True)
        self.cli("set", "A1", "OFFER")
        self.cli("set", "A1", "REJECTED", error=True)
        self.cli("reconcile", "A1", "--by", "lead", "--not-sent", "mistake", error=True)
        self.assertEqual(self.cli("show", "A1")["confirmation"], "message 331")

    def test_recover_abandoned_work_only(self):
        old = "2001-01-01T10:00:00Z"
        self.fixture([
            {"id": "A1", "status": "WORKING", "worker": "old", "updated": old},
            {"id": "A2", "status": "SUBMITTING", "worker": "old", "updated": old},
            {"id": "A3", "status": "QUEUED"},
        ])
        self.cli("begin", "A1", "--by", "old", "--cv", CV, error=True)
        self.cli("claim", "A3", "--by", "fresh")
        self.assertEqual(self.cli("recover"), {"recovered": ["A1"], "uncertain": ["A2"]})
        self.assertEqual(self.cli("take", "--by", "new")["id"], "A1")
        self.cli("begin", "A1", "--by", "old", "--cv", CV, error=True)
        self.cli("claim", "A2", "--by", "old", error=True)
        self.cli("set", "A2", "FAILED", "--by", "old", "--force", error=True)
        self.cli("reconcile", "A2", "--by", "old", error=True)
        self.cli("reconcile", "A2", "--by", "new", "--not-sent", "portal shows draft", error=True)
        self.cli("reconcile", "A2", "--by", "old", "--not-sent", "portal shows draft")
        self.assertEqual(self.cli("take", "--by", "new")["id"], "A2")
        self.assertIn("portal shows draft", self.cli("show", "A2")["notes"])

    def test_paused_or_offer_prevents_authorization(self):
        self.add()
        self.add("Beta")
        self.cli("take", "--by", "w")
        for status in ("STATUS: PAUSED by owner", "**Status:** paused", "STATUS: OFFER Employer",
                       "STATUS: APPLYING\nSTATUS: PAUSED", "STATUS: SETUP", "unreadable"):
            self.state.write_text(status)
            self.cli("take", "--by", "w", error=True)
            self.cli("begin", "A1", "--by", "w", "--cv", CV, error=True)
            self.cli("claim", "A2", "--by", "w", error=True)
        self.state.unlink()
        (self.folder / "TARGET.md").touch()
        self.cli("take", "--by", "w", error=True)
        self.state.write_text("STATUS: APPLYING")
        self.add("Gamma", "--status", "OFFER")
        self.cli("begin", "A1", "--by", "w", "--cv", CV, error=True)
        self.cli("take", "--by", "w", error=True)

    def test_waiting_and_condition(self):
        self.add()
        for bad in ("", "unsure", "ASK:  "):
            self.cli("set", "A1", "WAITING", "--note", bad, error=True)
        self.cli("set", "A1", "WAITING", "--note", "ask: eligible?")
        self.assertEqual(self.cli("waiting")["counts"], {"ASK": 1})
        self.cli("set", "A1", "QUEUED", "--if-status", "WAITING")
        self.cli("take", "--by", "w")
        result = self.cli("set", "A1", "QUEUED", "--if-status", "WAITING", error=True)
        self.assertEqual(result["status"], "WORKING")

    def test_migrate_without_loss_or_accidental_retry(self):
        self.fixture([
            {"id": "A1", "status": "WORKING", "notes": "[by legacy]"},
            {"id": "A2", "status": "FAILED", "notes": "outcome unknown: don't resubmit"},
            {"id": "A3", "status": "WAITING", "confirmation": "mail ID 987"},
            {"id": "A4", "status": "SUBMITTED", "custom": "£25,000\nline two"},
        ], HEADER[:13] + ["custom"])
        self.assertEqual(self.cli("recover")["uncertain"], ["A1", "A2", "A3"])
        for rid in ("A1", "A2", "A3"):
            self.cli("claim", rid, "--by", "w", error=True)
        self.assertEqual(self.add(), "A5")
        self.assertEqual(self.cli("show", "A4")["custom"], "£25,000\nline two")
        self.assertEqual(self.cli("show", "A1")["notes"], "[by legacy]")
        self.assertEqual(self.csv.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.cli("take", "--by", "w")["id"], "A5")

    def test_refuse_damaged_csv(self):
        for text in ("bad header", "id,status\nA1,QUEUED\nA1,OFFER", "id,status\nA1,QUEUED,extra"):
            self.csv.write_text(text)
            self.cli("add", "--company", "Acme", "--role", "Support", error=True)
            self.assertEqual(self.csv.read_text(), text)

    def test_legacy_uncertainty_distinguishes_submission_from_source(self):
        unknown = ["Outcome unverified", "Do not retry", "submit unconfirmed", "uncertain outcome",
                   "ack pending", "no receipt", "protected browser tab"]
        rows = [{"id": f"A{i}", "status": "FAILED" if i % 2 else "WAITING", "notes": note}
                for i, note in enumerate(unknown)]
        others = [{"id": "A10", "status": "FAILED", "notes": "unverified source"},
                  {"id": "A11", "status": "WAITING", "notes": "pay uncertain"}]
        self.fixture(rows + others, HEADER[:13])
        self.assertEqual(self.cli("recover")["uncertain"], [r["id"] for r in rows])
        self.cli("set", "A1", "QUEUED", error=True)
        self.cli("claim", "A2", "--by", "lead", error=True)
        self.cli("claim", "A10", "--by", "lead")
        self.cli("claim", "A11", "--by", "lead")


if __name__ == "__main__":
    unittest.main()
