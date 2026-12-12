"""Run mail.py against an isolated, paginated Gmail API on loopback. No mailbox needed."""
import base64
import email
import email.policy
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "mail.py"
USER = "owner@example.test"


class Gmail(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, obj, status=200):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(obj).encode())

    def do_GET(self):
        path, q = urlsplit(self.path).path, parse_qs(urlsplit(self.path).query)
        db = self.server
        if self.headers.get("Authorization") != "Bearer local-fixture":
            return self.respond({}, 401)
        if path == "/profile":
            return self.respond({"emailAddress": db.account})
        if path == "/labels":
            return self.respond({"labels": [{"name": n, "id": k, "type": "user"} for k, n in db.labels.items()]})
        if path == "/messages":
            query = q["q"][0]
            db.queries.append(query)
            rows = list(db.messages.values())
            if "-label:autopilot/seen" in query:
                rows = [m for m in rows if "seen" not in m["labelIds"]]
            if "after:" in query:
                cutoff = int(re.search(r"after:(\d+)", query)[1])
                rows = [m for m in rows if int(m["internalDate"]) / 1000 >= cutoff]
            if "subject:offer" in query:
                rows = [m for m in rows if "offer" in m["snippet"]]
            start = int(q.get("pageToken", [0])[0])
            end = start + min(2, int(q["maxResults"][0]))
            page = {"messages": [{"id": m["id"]} for m in rows[start:end]]}
            if len(rows) > end:
                page["nextPageToken"] = str(end)
            return self.respond(page)
        if path.startswith("/messages/"):
            row = db.messages[path.split("/")[2]]
            return self.respond({k: v for k, v in row.items() if k != "raw" or q["format"] == ["raw"]})
        return self.respond({}, 404)

    def do_POST(self):
        db = self.server
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/token":
            return self.respond({"access_token": "local-fixture", "expires_in": 3600})
        body = json.loads(raw or b"{}")
        if self.path == "/labels":
            key = f"Label_{len(db.labels)}"
            db.labels[key] = body["name"]
            return self.respond({"id": key})
        if self.path == "/messages/send":
            db.sent.append(body)
            return self.respond({"id": "ef"}, db.send_status)
        if self.path == "/drafts":
            db.drafts.append(body["message"])
            return self.respond({"message": {"id": "dd"}})
        if self.path.endswith("/modify"):
            row = db.messages[self.path.split("/")[2]]
            row["labelIds"] = list((set(row["labelIds"]) | set(body["addLabelIds"])) - set(body["removeLabelIds"]))
            return self.respond({})
        if self.path.endswith("/trash"):
            db.messages[self.path.split("/")[2]]["labelIds"].append("TRASH")
            return self.respond({})
        return self.respond({}, 404)


class MailTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = ThreadingHTTPServer(("127.0.0.1", 0), Gmail)
        threading.Thread(target=cls.db.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.db.shutdown()
        cls.db.server_close()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db.messages = {}
        self.db.labels = {"seen": "autopilot/seen", "old": "Job Search/Applied"}
        self.db.account = USER
        self.db.queries, self.db.drafts, self.db.sent, self.db.send_status = [], [], [], 200
        root = f"http://127.0.0.1:{self.db.server_port}"
        self.env = dict(HOME=tmp.name, JOBS_MAIL_ENV=str(self.home / "mail.env"), MAIL_GOOGLE_API_BASE=root,
                        MAIL_GOOGLE_TOKEN_URL=root + "/token", PATH=os.environ["PATH"])
        (self.home / "mail.env").write_text(f"MAIL_USER={USER}\nMAIL_GOOGLE_CLIENT_ID=fixture\n"
                                            "MAIL_GOOGLE_REFRESH_TOKEN=fixture-token\nMAIL_GOOGLE_CLIENT_SECRET=fixture-secret\n")

    def put(self, mid, subject, text="", labels=(), to=USER, reply_to=None, age=0, filename=None):
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = subject, "Employer <hr@example.test>", to
        msg["Message-ID"] = f"<{mid}@example.test>"
        if reply_to:
            msg["Reply-To"] = reply_to
        msg["Date"] = "Tue, 01 Jan 2002 01:23:45 +0000"  # receipt time takes precedence
        msg.set_content(text, subtype="html" if "<a " in text else "plain")
        if filename:
            msg.add_attachment(b"sample CV", maintype="application", subtype="pdf", filename=filename)
        self.db.messages[mid] = {
            "id": mid, "threadId": "thread-" + mid, "labelIds": list(labels), "snippet": text,
            "internalDate": str(int((time.time() - age * 86400) * 1000)),
            "payload": {"headers": [{"name": k, "value": v} for k, v in msg.items()]},
            "raw": base64.urlsafe_b64encode(msg.as_bytes()).decode().rstrip("="),
        }

    def cli(self, *args, fail=False):
        result = subprocess.run([sys.executable, SCRIPT, *args], cwd=self.home, env=self.env,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(bool(result.returncode), fail, result.stderr + result.stdout)
        self.assertNotIn("fixture-token", result.stdout + result.stderr)
        self.assertNotIn("fixture-secret", result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_unknown_charset_does_not_hide_an_offer(self):
        self.put("a", "Offer")
        raw = b"Content-Type: text/plain; charset=not-a-charset\r\n\r\nJob offer"
        self.db.messages["a"]["raw"] = base64.urlsafe_b64encode(raw).decode()
        self.assertIn("Job offer", self.cli("show", "a")["text"])

    def test_sweep_prioritises_backlog_and_keeps_floor_after_restart(self):
        for mid in ("a", "b", "c"):
            self.put(mid, "Job alert")
        self.put("d", "Next steps", "pleased to offer you the role", ["SPAM"], age=55)
        self.put("e", "Interview", labels=["seen"])
        (self.home / "STATE.md").write_text("- Last mail sweep (UTC): 2001-01-01 01:02\n")
        page = self.cli("sweep", "--max", "3")
        self.assertTrue(page["more"])
        self.assertRegex(page["messages"][0], r"^d .*offer\?.*\[spam\]")
        self.assertTrue(all("in:anywhere" in q for q in self.db.queries))
        (self.home / "STATE.md").unlink()
        self.cli("label", "d", "--add", "autopilot/seen", "--add", "Jobs/Offer")
        more = self.cli("sweep")
        self.assertFalse(more["more"])
        self.assertEqual(more["count"], 3)
        self.assertEqual(page["since"], more["since"])
        self.assertEqual(self.cli("sweep", "--all")["count"], 5)
        self.assertEqual(self.cli("sweep", "--all", "--since", "2h")["count"], 4)
        self.assertIn("Jobs/Offer", self.cli("labels")["labels"])

    def test_links_sanitised_even_when_anchor_contains_link(self):
        self.put("a", "See HTTPS://example.test/hidden", '<a href="https://hr.test/reset/hidden?abc=hidden">'
                 'https://hr.test/reset/hidden</a> <a href="https://hr.test/jobs?jk=1&token=hidden">One</a> '
                 '<a href="https://hr.test/jobs?jk=2&amp;utm_id=hidden">Two</a>')
        shown = self.cli("show", "a")
        self.assertNotIn("hidden", json.dumps(shown))
        self.assertEqual([x["url"].split("?")[-1] for x in shown["links"][1:]], ["jk=1", "jk=2"])
        self.assertIn("hidden", json.dumps(self.cli("show", "a", "--full-links")))
        self.assertNotIn("hidden", json.dumps(self.cli("search", "in:anywhere")))

    def test_codes_match_exact_alias_even_if_from_spam(self):
        self.put("a", "Verification code", "Your code is 543210", ["SPAM"], "owner+shop@example.test")
        self.put("b", "Verification code", "Your code is 333333", to="xowner+shop@example.test")
        codes = self.cli("codes", "--to", "owner+shop@example.test")
        self.assertEqual(codes["count"], 1)
        self.assertEqual(codes["messages"][0]["codes"], ["543210"])

    def test_attachment_avoids_path_escape_collision_and_dangling_symlink(self):
        self.put("a", "CV", filename="../CV.pdf")
        cv = self.home / "cv"
        cv.mkdir()
        (cv / "CV.pdf").write_bytes(b"keep")
        (cv / "CV-1.pdf").symlink_to(self.home / "outside")
        saved = self.cli("attachments", "a", "--out", "cv")["saved"][0]
        self.assertEqual(saved["path"], "cv/CV-2.pdf")
        self.assertEqual((cv / "CV.pdf").read_bytes(), b"keep")
        self.assertFalse((self.home / "outside").exists())
        self.assertEqual((cv / "CV-2.pdf").stat().st_mode & 0o777, 0o600)

    def test_protects_job_mail_and_blocks_label_bypass(self):
        self.put("a", "Update", labels=["old"])
        self.put("b", "Conditional offer", labels=["SPAM"])
        self.put("c", "Alert", labels=["STARRED"])
        self.put("d", "Newsletter")
        for args in [("trash", "d", "a"), ("delete", "b", "--permanent"), ("spam", "c"),
                     ("label", "b", "--add", "TRASH")]:
            self.assertIn("error", self.cli(*args, fail=True))
        self.assertNotIn("TRASH", self.db.messages["d"]["labelIds"])
        self.cli("trash", "d")
        self.assertIn("TRASH", self.db.messages["d"]["labelIds"])

    def test_one_recipient_and_matching_account(self):
        for args in [("--subject", "Re: test"), ("--subject", "New", "--cc", USER),
                     ("--subject", "New", "--to", USER)]:
            self.cli("send", "--to", USER, "--body", "Hi", *args, fail=True)
        self.cli("send", "--to", f"{USER},hr@example.test", "--body", "Hi", "--subject", "New", fail=True)
        self.db.account = "another@example.test"
        self.cli("send", "--to", USER, "--body", "Hi", "--subject", "New", fail=True)
        self.assertEqual(self.db.sent, [])
        self.db.account = USER
        self.assertTrue(self.cli("send", "--to", USER, "--body", "Hi", "--subject", "New")["sent"])

    def test_reply_bound_to_approved_contents_including_attachment_and_recipient(self):
        self.put("a", "Details", reply_to="team@example.test")
        self.put("b", "More", reply_to="team@example.test, extra@example.test")
        attachment = self.home / "notes.txt"
        attachment.write_text("original")
        args = ["--body", "Thank you", "--attach", "notes.txt"]
        self.cli("draft", "--reply-to-id", "b", *args, fail=True)
        draft = self.cli("draft", "--reply-to-id", "a", *args)
        self.assertEqual(draft["to"], "team@example.test")
        self.assertEqual(len(self.db.drafts), 1)
        send = ["reply", "a", "--draft-hash", draft["draft_hash"], "--to", draft["to"]]
        self.cli(*send, *args, fail=True)
        send += ["--approved", "Yes"]
        self.cli(*send, "--body", "different", fail=True)
        self.cli(*send[:5], "other@example.test", *send[6:], *args, fail=True)
        attachment.write_text("changed")
        self.cli(*send, *args, fail=True)
        attachment.write_text("original")
        self.assertFalse(self.db.sent)
        self.assertTrue(self.cli(*send, *args)["sent"])
        self.cli(*send, *args, fail=True)
        self.assertEqual(len(self.db.sent), 1)
        sent = self.db.sent[0]
        self.assertEqual(sent["threadId"], "thread-a")
        msg = email.message_from_bytes(base64.urlsafe_b64decode(sent["raw"]), policy=email.policy.default)
        self.assertEqual(msg["To"], draft["to"])
        self.assertEqual(msg["In-Reply-To"], "<a@example.test>")
        self.assertIn(draft["draft_hash"], (self.home / "JOURNAL.md").read_text())

    def test_ambiguous_network_outcome_blocks_replay(self):
        self.put("a", "Details")
        d = self.cli("draft", "--reply-to-id", "a", "--body", "Hi")
        self.db.send_status = 503
        for _ in range(2):
            self.cli("reply", "a", "--body", "Hi", "--to", d["to"], "--approved", "Yes",
                     "--draft-hash", d["draft_hash"], fail=True)
        self.assertEqual(len(self.db.sent), 1)

    def test_campaign_requires_one_matching_cv_active_job_and_one_dispatch(self):
        def track(*args):
            result = subprocess.run([sys.executable, SCRIPT.with_name("track.py"), *args], cwd=self.home,
                                    env=self.env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        (self.home / "STATE.md").write_text("STATUS: APPLYING\n")
        (self.home / "cv").mkdir()
        (self.home / "letters").mkdir()
        (self.home / "letters/A1.txt").write_text("Application letter.")
        cv = self.home / "cv/original.pdf"
        cv.write_bytes(b"role specific CV")
        track("add", "--company", "Example", "--role", "Support")
        track("take", "--by", "agent")
        send = ["send", "--to", "jobs@example.test", "--subject", "Application", "--body-file", "letters/A1.txt"]
        self.cli(*send, "--attach", "cv/original.pdf", fail=True)
        args = send + ["--application", "A1", "--by", "agent", "--attach", "cv/original.pdf"]
        self.cli(*args, fail=True)
        track("begin", "A1", "--by", "agent", "--cv", "cv/original.pdf")
        self.cli(*args, "--by", "someone", fail=True)
        self.cli(*args, "--attach", "mail.env", fail=True)
        self.cli(*args[:-1], "mail.env", fail=True)
        cv.write_bytes(b"changed")
        self.cli(*args, fail=True)
        cv.write_bytes(b"role specific CV")
        (self.home / "STATE.md").write_text("STATUS: PAUSED\n")
        self.cli(*args, fail=True)
        self.assertFalse(self.db.sent)
        (self.home / "STATE.md").write_text("STATUS: APPLYING\n")
        self.assertEqual(self.cli(*args)["id"], "ef")
        self.cli(*args, fail=True)
        self.assertEqual(len(self.db.sent), 1)
        msg = email.message_from_bytes(base64.urlsafe_b64decode(self.db.sent[0]["raw"]), policy=email.policy.default)
        self.assertEqual(next(msg.iter_attachments()).get_payload(decode=True), b"role specific CV")

    def test_reply_requires_active_campaign_even_with_matching_draft(self):
        self.put("a", "Availability")
        d = self.cli("draft", "--reply-to-id", "a", "--body", "Hi")
        send = ["reply", "a", "--body", "Hi", "--to", d["to"], "--approved", "Yes", "--draft-hash", d["draft_hash"]]
        state = self.home / "STATE.md"
        for status in ("PAUSED", "OFFER Example", "SETUP"):
            state.write_text("STATUS: " + status + "\n")
            self.assertIn("not active", self.cli(*send, fail=True)["error"])
        state.write_text("STATUS: APPLYING\n")
        tracker = self.home / "applications.csv"
        tracker.write_text("id,status\nA1,OFFER\n")
        self.assertIn("not active", self.cli(*send, fail=True)["error"])
        self.assertFalse(self.db.sent)
        self.assertFalse((self.home / "work/replies").exists())
        tracker.write_text("id,status\nA1,INTERVIEW\n")
        self.assertTrue(self.cli(*send)["sent"])
