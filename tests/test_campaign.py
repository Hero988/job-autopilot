"""Campaign CLI tests, including a real browser, local employer and simulated Gmail endpoint."""
import base64
import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
CV = "Alex Smith\nalex@example.test\nService associate, Paper Mill Ltd, 2021–2025\nHandled email enquiries and returns.\n"
TARGET = "Remote support jobs anywhere in the UK"


class Campaign:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        (self.folder / ".autopilot").symlink_to(ROOT)
        self.env = {**os.environ, "HOME": tmp.name, "JOBS_TZ": "Europe/London",
                    "JOBS_MAIL_ENV": str(self.folder / "mail.env")}
        (self.folder / "My CV.txt").write_text(CV)
        self.setup()

    def setup(self):
        subprocess.run(["bash", ".autopilot/scripts/setup.sh", "--offline", "--cv", "My CV.txt", "--target", TARGET],
                       text=True, env=self.env, cwd=self.folder, check=True, capture_output=True, timeout=15)

    def cli(self, script, *args, data=None, fail=False):
        result = subprocess.run([sys.executable, f".autopilot/scripts/{script}.py", *args],
                                text=True, cwd=self.folder, env=self.env, capture_output=True, timeout=50,
                                input=json.dumps(data) if data else None)
        self.assertEqual(result.returncode == 0, not fail, (script, args, result.stdout, result.stderr))
        self.assertNotIn("Traceback", result.stderr)
        if not fail:
            return json.loads(result.stdout)

    def add(self, company):
        return self.cli("track", "add", "--company", company, "--role", "Support")["id"]


class CampaignTests(Campaign, unittest.TestCase):
    def test_site_account_alias_is_private_and_reused(self):
        (self.folder / "mail.env").write_text("MAIL_USER=alex@example.test\n")
        first = self.cli("track", "acct", "new", "Acme Portal")
        self.assertEqual(first["email"], "alex+acme-portal@example.test")
        path = self.folder / "secrets/accounts.json"
        stored = json.loads(path.read_text())["acme-portal"]["password"]
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        second = self.cli("track", "acct", "new", "acme-portal", "--email", "alex@example.test")
        self.assertNotIn(stored, json.dumps([first, second, self.cli("track", "acct", "list")]))
        self.assertEqual(json.loads(path.read_text())["acme-portal"]["password"], stored)

    def test_partial_setup_and_upgrade(self):
        ignore = self.folder / ".gitignore"
        ignore.write_text("custom-entry")
        self.cli("campaign", "pause", "awaiting owner")
        self.setup()
        self.setup()
        self.assertIn("custom-entry", ignore.read_text().splitlines())
        self.assertEqual(ignore.read_text().count("INBOX.md"), 1)
        self.assertEqual(self.cli("campaign", "resume")["status"], "SETUP")
        self.add("New")
        self.assertNotIn("apply", self.cli("campaign", "brief")["due"])
        self.cli("campaign", "start")
        self.cli("track", "set", "A1", "WAITING", "--note", "ASK: [missing]")
        self.cli("campaign", "sync")
        self.assertEqual(self.cli("campaign", "brief")["review_waiting"], ["A1"])

    def test_campaign_files_stay_private_on_setup_and_upgrade(self):
        subprocess.run(["git", "init", "-q"], cwd=self.folder, env=self.env, check=True)
        for name in ("personal notes.md", "search.json", "mail.env", "next-steps/interview.txt",
                     "work/receipt.png", "secrets/accounts.json", "other upload.docx"):
            (self.folder / name).touch()
        for upgrade in (False, True):
            if upgrade:
                (self.folder / ".gitignore").write_text("*\n!.env\n!PROFILE.md\n")
                self.setup()
            visible = subprocess.check_output(
                ["git", "ls-files", "--others", "--exclude-standard"],
                cwd=self.folder, env=self.env, text=True)
            self.assertEqual(visible, "")

    def test_setup_idempotent_pause_and_resume(self):
        self.assertEqual(self.cli("campaign", "brief")["status"], "SETUP")
        self.cli("campaign", "start")
        self.cli("campaign", "tick", "mail")
        self.assertNotIn("mail", self.cli("campaign", "brief")["due"])
        self.assertIn(TARGET, (self.folder / "TARGET.md").read_text())
        self.cli("campaign", "pause", "owner requested")
        self.setup()
        self.assertEqual(self.cli("campaign", "brief")["due"], [])
        self.cli("campaign", "start", fail=True)
        self.cli("campaign", "resume")
        self.assertEqual(self.cli("campaign", "brief")["status"], "APPLYING")
        self.assertEqual((self.folder / "cv/original.txt").read_text(), CV)
        self.assertFalse((self.folder / ".config").exists())
        self.cli("campaign", "init", "--cv", "My CV.txt", "--target", "different", fail=True)

    def test_reusable_answers_parallel_owner_questions_and_inbox(self):
        self.cli("campaign", "start")
        def block(i):
            job = self.add(str(i))
            self.cli("track", "claim", job, "--by", str(i))
            self.cli("campaign", "ask", job, "--by", str(i), "--fact", "notice=Notice period?",
                     *(["--fact", "shifts=Which shifts?"] if i else []))
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(block, (0, 1)))
        owner = self.folder / "OWNER.md"
        self.assertEqual(owner.read_text().count("Notice period?"), 1)
        self.assertIn("2 jobs", owner.read_text())
        third = self.add("New")
        self.assertEqual(self.cli("track", "take", "--by", "lead")["id"], third)
        self.cli("track", "set", third, "WAITING", "--by", "lead", "--note", "CHECK: human verification")
        (self.folder / "INBOX.md").write_text("Two weeks\nWeekdays only\n")
        self.assertEqual(self.cli("campaign", "brief")["unread"][0]["message"], "Two weeks")
        self.assertEqual(len(self.cli("campaign", "resolve", "notice", "--answer", "Two weeks")["requeued"]), 1)
        self.cli("campaign", "resolve", "notice", "--answer", "Two months", fail=True)
        self.cli("campaign", "read-through", "1")
        self.assertEqual(self.cli("campaign", "brief")["unread"], [{"line": 2, "message": "Weekdays only"}])
        self.cli("campaign", "read-through", "3", fail=True)
        self.cli("campaign", "resolve", "shifts", "--answer", "Weekdays only")
        self.assertEqual(len(self.cli("track", "next")), 2)
        self.assertIn("human verification", owner.read_text())
        self.assertNotIn("Notice period?", owner.read_text())
        self.assertEqual((self.folder / "PROFILE.md").read_text().count("[fact:notice]"), 1)


class Employer(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, obj):
        self.send_response(200)
        html = isinstance(obj, str)
        self.send_header("Content-Type", "text/html" if html else "application/json")
        self.end_headers()
        self.wfile.write(obj.encode() if html else json.dumps(obj).encode())

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/apply":
            return self.respond("""<form method=post action=/submit enctype=multipart/form-data>
                <label>Name <input required name=name></label>
                <label>CV <input required name=cv type=file></label><button>Apply</button></form>""")
        if path == "/labels":
            return self.respond({"labels": []})
        if path == "/profile":
            return self.respond({"emailAddress": "alex@example.test"})
        if path == "/messages":
            return self.respond({"messages": [{"id": "aa"}] if self.server.receipts else []})
        if path == "/messages/aa":
            msg = EmailMessage()
            msg["Subject"] = self.server.subject
            msg["From"] = "Careers <jobs@mill.example>"
            msg["To"] = "alex@example.test"
            msg.set_content(self.server.subject + " for the Support role.")
            return self.respond({"id": "aa", "threadId": "ab", "labelIds": ["INBOX"],
                                 "raw": base64.urlsafe_b64encode(msg.as_bytes()).decode(),
                                 "internalDate": str(int(time.time() * 1000)), "snippet": self.server.subject,
                                 "payload": {"headers": [{"name": k, "value": v} for k, v in msg.items()]}})
        self.send_error(404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/token":
            return self.respond({"access_token": "fixture"})
        if self.path == "/submit":
            self.server.receipts.append(body)
            return self.respond("Thank you")
        self.send_error(404)


@unittest.skipUnless(shutil.which("Xvfb") and (shutil.which("google-chrome") or shutil.which("chromium")),
                     "requires system Chrome and Xvfb")
class BrowserJourney(Campaign, unittest.TestCase):
    def test_apply_crash_recover_offer(self):
        from playwright.sync_api import sync_playwright
        server = ThreadingHTTPServer(("127.0.0.1", 0), Employer)
        self.addCleanup(server.server_close)
        server.receipts = []
        server.subject = "We have received your application"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        self.env.update(MAIL_GOOGLE_API_BASE=base, MAIL_GOOGLE_TOKEN_URL=base + "/token",
                        JOBS_DISPLAY=f":{secrets.randbelow(4000) + 600}",
                        JOBS_STATE_DIR=str(self.folder / "browser"))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.env["JOBS_CDP_PORT"] = str(sock.getsockname()[1])
        (self.folder / "mail.env").write_text("MAIL_USER=alex@example.test\nMAIL_GOOGLE_CLIENT_ID=fixture\n"
                                              "MAIL_GOOGLE_CLIENT_SECRET=fixture\nMAIL_GOOGLE_REFRESH_TOKEN=fixture\n")
        (self.folder / "search.json").write_text(json.dumps({"queries": ["support"], "remote": True}))
        (self.folder / "jobs.json").write_text(json.dumps([{"company": "Mill", "title": "Support", "remote": True,
                                                          "url": base + "/apply", "location": "UK"}]))
        job, = self.cli("discover", "--input", "jobs.json")["jobs"]
        self.cli("track", "add", "--company", job["company"], "--role", job["title"], "--url", job["url"])
        self.assertEqual(self.cli("discover", "--input", "jobs.json")["count"], 0)
        self.assertEqual(self.cli("mail", "sweep")["count"], 0)
        self.cli("campaign", "start")
        self.assertEqual(self.cli("track", "take", "--by", "helper")["id"], "A1")
        source = self.cli("cv", "extract", "cv/original.txt")
        plan = {"source_sha256": source["sha256"], "name": "L1", "contact": ["L2"], "role": "Support",
                "sections": [{"heading": "Experience", "items": [
                    {"text": source["lines"]["L3"], "style": "heading", "sources": ["L3"]},
                    {"text": "Handled returns and customer enquiries by email.", "sources": ["L4"]}]}]}
        artifact = self.cli("cv", "build", "A1", "cv/original.txt", "-", data=plan)
        self.assertEqual(artifact, self.cli("cv", "verify", "A1", "cv/original.txt"))
        self.addCleanup(self.cli, "browser", "stop")
        chrome = self.cli("browser", "start")
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(chrome["cdp"])
            ctx = browser.contexts[0]
            page = ctx.new_page()
            page.goto(job["url"])
            session = ctx.new_cdp_session(page)
            tab = session.send("Target.getTargetInfo")["targetInfo"]["targetId"]
            state = self.cli("forms", "inspect", tab)
            answers = {"f1": "Alex Smith", "f2": {"file": artifact["pdf"]}}
            result = self.cli("forms", "fill", tab, "--application", "A1", "--by", "helper", "--plan", "-", data={"snapshot": state["snapshot"], "answers": answers})
            self.assertEqual(result["verified"], ["f1", "f2"])
            self.assertEqual(result["required_missing"], [])
            row = self.cli("track", "begin", "A1", "--by", "helper", "--cv", artifact["pdf"])
            self.assertEqual(row["status"], "SUBMITTING")
            page.get_by_role("button", name="Apply").click()
            page.wait_for_url(base + "/submit")
            browser.close()  # simulate a worker exiting before recording proof
        pdf = (self.folder / artifact["pdf"]).read_bytes()
        self.assertEqual(hashlib.sha256(pdf).hexdigest(), row["cv_sha256"])
        self.assertIn(pdf, server.receipts[0])
        self.assertEqual(self.cli("track", "recover")["uncertain"], ["A1"])
        self.assertIsNone(self.cli("track", "take", "--by", "replacement"))
        self.assertEqual(self.cli("mail", "sweep")["count"], 1)
        self.assertIn("received your application", self.cli("mail", "show", "aa")["subject"])
        self.cli("track", "set", "A1", "SUBMITTED", "--by", "helper", "--confirmation", "email aa")
        self.add("Next employer")
        self.cli("track", "take", "--by", "worker2")
        server.subject = "Conditional offer of employment"
        self.assertIn("offer?", self.cli("mail", "sweep")["messages"][0])
        self.assertEqual(self.cli("mail", "show", "aa")["subject"], server.subject)
        self.cli("track", "set", "A1", "OFFER", "--note", "Confirmed by email")
        self.cli("track", "begin", "A2", "--by", "worker2", "--cv", "cv/original.txt", fail=True)
        self.cli("campaign", "sync")
        self.assertIn("STATUS: OFFER Mill", (self.folder / "STATE.md").read_text())
        self.cli("campaign", "resume", fail=True)
        self.assertEqual(len(server.receipts), 1)
