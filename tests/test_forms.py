"""Offline application form against an isolated Chromium and a synthetic local employer."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


CHROME = shutil.which("chromium") or shutil.which("google-chrome")
SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "forms.py"
EMPLOYER = b"""<!doctype html><meta charset=utf-8>
<form onsubmit="window.wasSubmitted=true; return false">
<label>Full Name<input required maxlength=50 name=name></label>
<input aria-labelledby=em type=email required><span id=em>Contact email</span>
<label>Region<select required><option value="">Pick one</option>
<option disabled>Closed</option><option value="gb">United Kingdom</option></select></label>
<fieldset><legend>Weekend shifts?</legend>
<label>Yes<input type=radio name=weekend required></label>
<label>No<input type=radio name=weekend required></label></fieldset>
<label>Marketing<input type=checkbox checked></label>
<label>CV<input type=file accept=".pdf" required style="display:none"></label>
<textarea placeholder="Experience" minlength=4></textarea>
<input type=hidden value=HIDDEN_SECRET><input type=password value=PRIVATE_SECRET>
<input aria-label="Not editable" disabled>
<button type=submit>Apply</button></form>
<iframe srcdoc="<label>Message<input required></label>"></iframe>"""


class Employer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(EMPLOYER)


@unittest.skipUnless(CHROME and sync_playwright, "needs system Chrome and playwright")
class FormTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.folder = Path(temp.name)
        (cls.folder / "cv").mkdir()
        (cls.folder / "cv/original.pdf").write_bytes(b"%PDF-1.6\nTest upload")
        (cls.folder / "private.pdf").write_text("private")
        (cls.folder / "cv/escape.pdf").symlink_to(cls.folder / "private.pdf")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Employer)
        cls.addClassCleanup(httpd.server_close)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        cls.addClassCleanup(httpd.shutdown)
        cls.url = f"http://127.0.0.1:{httpd.server_port}/apply?secret=QUERY_SECRET"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cls.env = dict(os.environ, JOBS_CDP_PORT=str(port), JOBS_STATE_DIR=temp.name)
        proc = subprocess.Popen([CHROME, "--headless", "--password-store=basic", "--no-first-run", "--disable-background-networking",
                                 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                                 f"--user-data-dir={temp.name}/chrome-profile",
                                 f"--remote-debugging-port={port}", "about:blank"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.addClassCleanup(proc.wait, timeout=10)
        cls.addClassCleanup(proc.terminate)
        for _ in range(100):
            if proc.poll() is not None:
                raise RuntimeError("The test browser exited before CDP started.")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=.1).close()
                break
            except OSError:
                time.sleep(.05)
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        cls.addClassCleanup(browser.close)
        cls.context = browser.contexts[0]

    def setUp(self):
        (self.folder / "STATE.md").write_text("STATUS: APPLYING\n")
        (self.folder / "applications.csv").write_text(
            "id,status,worker,updated\nA1,WORKING,owner,2099-01-01T00:00:00Z\n")
        self.page = self.context.new_page()
        self.addCleanup(self.page.close)
        self.page.goto(self.url)
        cdp = self.context.new_cdp_session(self.page)
        self.tab = cdp.send("Target.getTargetInfo")["targetInfo"]["targetId"]
        cdp.detach()

    def cli(self, plan=None, success=True, tab=None):
        cmd = [sys.executable, str(SCRIPT), "fill" if plan else "inspect", tab or self.tab]
        if plan:
            cmd += ["--plan", "-", "--application", "A1", "--by", "owner"]
        run = subprocess.run(cmd, input=json.dumps(plan), text=True, capture_output=True,
                             cwd=self.folder, env=self.env, timeout=35)
        self.assertEqual(run.returncode, 0 if success else 1, (run.stdout, run.stderr))
        self.assertNotIn("SECRET", run.stdout + run.stderr)
        return json.loads(run.stdout)

    def test_fill_verify_and_upload_without_submitting(self):
        data = self.cli()
        self.assertEqual(data["fields"]["f1"]["maxlength"], "50")
        self.assertEqual(data["fields"]["f2"]["label"], "Contact email")
        self.assertEqual(data["fields"]["f3"]["options"], ["Pick one", None, "United Kingdom"])
        self.assertEqual(data["fields"]["f5"]["group"], "Weekend shifts?")
        self.assertTrue(data["fields"]["f7"]["hidden"])
        self.assertEqual(data["fields"]["f9"]["blocked"], "sensitive")
        self.assertEqual(data["fields"]["f10"]["blocked"], "locked")
        self.assertEqual(data["required_missing"], ["f1", "f2", "f3", "f4", "f5", "f7", "f11"])
        answers = {"f1": "A. SECRET", "f2": "candidate@example.org", "f3": "United Kingdom",
                   "f5": True, "f6": False, "f7": {"file": "cv/original.pdf"},
                   "f8": "Good with people.", "f11": "Hello."}
        result = self.cli({"snapshot": data["snapshot"], "answers": answers})
        self.assertEqual(result["verified"], list(answers))
        self.assertFalse(result["required_missing"])
        self.assertFalse(result["invalid"])
        self.assertEqual(self.page.locator("select").input_value(), "gb")
        self.assertEqual(self.page.locator("input[type=file]").evaluate("el=>el.files[0].name"), "original.pdf")
        self.assertFalse(self.page.evaluate("window.wasSubmitted"))

    def test_stale_snapshot_and_wrong_tab(self):
        data = self.cli()
        self.page.locator('[name=name]').evaluate("e => e.setAttribute('aria-label','New label')")
        plan = {"snapshot": data["snapshot"], "answers": {"f1": "Sample"}}
        self.assertIn("changed", self.cli(plan, False)["error"])
        self.assertIn("missing", self.cli(plan, False, "unknown")["error"])
        self.assertEqual(self.page.locator("[name=name]").input_value(), "")

    def test_refuse_unsafe_plan_before_typing(self):
        snapshot = self.cli()["snapshot"]
        (self.folder / "cv/A2").mkdir(exist_ok=True)
        (self.folder / "cv/A2/CV.pdf").write_bytes(b"Wrong application")
        for key, value in [("f7", {"file": "cv/A2/CV.pdf"}), ("f7", {"file": "cv/escape.pdf"}), ("f9", "SECRET"),
                           ("f3", "Closed"), ("f6", "false"), ("f123", "Unknown")]:
            with self.subTest(key=key):
                plan = {"snapshot": snapshot, "answers": {"f1": "Never type", key: value}}
                self.assertIn("error", self.cli(plan, False))
                self.assertEqual(self.page.locator("[name=name]").input_value(), "")

    def test_paused_campaign_blocks_fill(self):
        plan = {"snapshot": self.cli()["snapshot"], "answers": {"f1": "Name"}}
        (self.folder / "STATE.md").write_text("STATUS: PAUSED by owner\n")
        self.assertIn("PAUSED", self.cli(plan, False)["error"])
        self.assertEqual(self.page.locator("[name=name]").input_value(), "")

    def test_replaced_field_cannot_count_as_verified(self):
        self.page.evaluate("""() => document.querySelector('[name=name]').oninput = e => {
            const replacement = e.target.cloneNode()
            replacement.value = ''
            e.target.replaceWith(replacement)
        }""")
        plan = {"snapshot": self.cli()["snapshot"], "answers": {"f1": "Name"}}
        self.assertEqual(self.cli(plan, False)["mismatch"], ["f1"])

    def test_challenge_and_otp_block_fill(self):
        self.page.evaluate("""() => document.body.insertAdjacentHTML('beforeend',
            '<span>Verify you are human</span><input autocomplete="one-time-code">')""")
        data = self.cli()
        self.assertIn("visible challenge", data["human_checks"])
        self.assertIn("human check", [f.get("blocked") for f in data["fields"].values()])
        self.assertIn("Human check", self.cli({"snapshot": data["snapshot"],
                                               "answers": {"f1": "A"}}, False)["error"])
        self.assertEqual(self.page.locator("[name=name]").input_value(), "")

    def test_site_changes_answer_or_relabels_next_field(self):
        self.page.evaluate("""() => document.querySelector('[name=name]').oninput = e => {
            e.target.value = e.target.value.toUpperCase()
            document.querySelector('#em').textContent = 'Changed field'
        }""")
        snapshot = self.cli()["snapshot"]
        result = self.cli({"snapshot": snapshot, "answers": {"f1": "Name SECRET"}}, False)
        self.assertEqual(result["mismatch"], ["f1"])
        self.page.reload()
        self.page.evaluate("""() => document.querySelector('[name=name]').oninput = () =>
            document.querySelector('#em').textContent = 'Changed field'""")
        result = self.cli({"snapshot": self.cli()["snapshot"],
                           "answers": {"f1": "Name", "f2": "person@example.org"}}, False)
        self.assertIn("changed", result["error"])
        self.assertEqual(self.page.locator("input[type=email]").input_value(), "")


if __name__ == "__main__":
    unittest.main()
