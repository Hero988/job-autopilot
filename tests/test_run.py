"""Integration tests with synthetic stdin agents in isolated campaign folders."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


RUN = Path(__file__).resolve().parents[1] / "scripts" / "run.py"

AGENT = """
import os, signal, sys, time
from pathlib import Path
assert 'campaign.py brief' in sys.stdin.read()
with open('calls', 'a') as f:
    print('called', file=f)
"""


class RunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "STATE.md"
        self.tracker = self.root / "applications.csv"
        self.inbox = self.root / "INBOX.md"
        (self.root / "AGENTS.md").write_text("Local test")
        (self.root / "OWNER.md").write_text("Initial")
        self.state.write_text("STATUS: APPLYING")
        self.tracker.write_text("id,status\nA1,QUEUED\n")

    def start(self, code="", *options, extra=()):
        command = [sys.executable, str(RUN), *options, "--", sys.executable, "-c", AGENT + code, *extra]
        proc = subprocess.Popen(command, cwd=self.root, stdout=subprocess.PIPE,
                                env=dict(os.environ, JOBS_STATE_DIR=str(self.root / "browser")),
                                stderr=subprocess.STDOUT, text=True)
        self.addCleanup(self.cleanup, proc)
        return proc

    @staticmethod
    def cleanup(proc):
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=6)
        proc.stdout.close()

    def finish(self, proc, expected=0):
        output = proc.communicate(timeout=9)[0]
        self.assertEqual(proc.returncode, expected, output)
        return output

    def wait_for(self, file):
        end = time.monotonic() + 5
        while not (self.root / file).exists():
            if time.monotonic() > end:
                self.fail(f"Worker did not create {file}")
            time.sleep(0.03)

    def test_required_delimiter_and_initialized_campaign(self):
        for args in ([], ["missing-command"], ["--", "missing-command"],
                     ["--cycles", "0", "--", "missing-command"]):
            result = subprocess.run([sys.executable, str(RUN), *args], cwd=self.root,
                                    capture_output=True, timeout=3)
            self.assertEqual(result.returncode, 2)
        self.state.unlink()
        self.finish(self.start(), 2)
        self.assertFalse((self.root / "calls").exists())

    def test_stopped_or_invalid_never_launches(self):
        for status, rc in [("PAUSED reason", 0), ("OFFER company", 0), ("BROKEN", 2),
                           ("SETUP\nSTATUS: APPLYING", 2)]:
            with self.subTest(status=status):
                self.state.write_text("STATUS: " + status)
                self.finish(self.start(), rc)
        self.state.write_text("STATUS: APPLYING")
        self.tracker.write_text("id,status\nA1,OFFER\n")
        self.assertIn("OFFER", self.finish(self.start()))
        self.tracker.write_text("broken-header\n")
        self.finish(self.start(), 2)
        self.tracker.unlink()
        self.finish(self.start(), 2)
        self.assertFalse((self.root / "calls").exists())

    def test_literal_argv_stdin_privacy_and_changed_questions(self):
        self.state.write_text("STATUS: SETUP")
        proc = self.start("""
assert sys.argv[1] == '$(touch injected)'
print('private' * 100000)
print('private', file=sys.stderr)
Path('OWNER.md').write_text('private')
""", "--cycles", "1", extra=["$(touch injected)"])
        output = self.finish(proc)
        self.assertIn("OWNER.md changed", output)
        self.assertNotIn("private", output)
        self.assertFalse((self.root / "injected").exists())

    def test_owner_reply_wakes_idle_agent(self):
        proc = self.start("""
if Path('calls').read_text().count('called') == 2:
    assert Path('INBOX.md').read_text() == 'Yes'
""", "--cycles", "2", "--interval", "120")
        self.wait_for("calls")
        time.sleep(1)
        self.inbox.write_text("Yes")
        self.finish(proc)
        self.assertEqual((self.root / "calls").read_text().count("called"), 2)

    def test_campaign_reply_releases_job_and_stays_read_across_invocations(self):
        source = RUN.parents[1]
        (self.root / ".autopilot").symlink_to(source, target_is_directory=True)
        (self.root / "PROFILE.md").write_text("# Candidate\n")
        self.tracker.write_bytes((source / "templates/campaign/applications.csv").read_bytes())
        job = """
import json, subprocess
def call(script, *args):
    return json.loads(subprocess.check_output(
        [sys.executable, '.autopilot/scripts/' + script + '.py', *args]))
def control(*args):
    return call('campaign', *args)
brief = control('brief')
if not brief['counts']:
    call('track', 'add', '--company', 'Demo', '--role', 'Agent')
    call('track', 'take', '--by', 'worker')
    control('ask', 'A1', '--by', 'worker', '--fact', 'notice=Notice period?')
    Path('asked').touch()
elif brief['unread']:
    msg, = brief['unread']
    assert msg['message'] == 'notice: one week'
    assert control('resolve', 'notice', '--answer', 'one week')['requeued'] == ['A1']
    control('read-through', str(msg['line']))
else:
    assert brief['counts'] == {'QUEUED': 1}
    Path('resumed').touch()
"""
        proc = self.start(job, "--cycles", "2", "--interval", "120")
        self.wait_for("asked")
        self.assertIn("Notice period?", (self.root / "OWNER.md").read_text())
        self.inbox.write_text("notice: one week\n")
        self.finish(proc)
        self.finish(self.start(job, "--cycles", "1"))
        self.assertTrue((self.root / "resumed").exists())
        self.assertNotIn("Notice period?", (self.root / "OWNER.md").read_text())
        self.assertEqual((self.root / "PROFILE.md").read_text().count("one week"), 1)

    def test_backoff_after_failure_and_bounded_retries(self):
        proc = self.start("""
if Path('calls').read_text().count('called') == 1:
    Path('INBOX.md').write_text("owner reply during worker")
    sys.exit(12)
""", "--cycles", "2")
        output = self.finish(proc)
        self.assertIn("Retrying in 15s", output)
        self.assertIn("Cycle 2 completed", output)
        self.finish(self.start("sys.exit(15)", "--cycles", "1"), 1)

    def test_exclusive_lock_and_pause_stops_process_group(self):
        proc = self.start("""
pid = os.fork()
if pid == 0:
    def done(*args):
        Path('helper-stopped').touch()
        sys.exit()
    signal.signal(signal.SIGTERM, done)
    Path('helper-ready').touch()
    time.sleep(60)
else:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    os.waitpid(pid, 0)
""")
        self.wait_for("helper-ready")
        self.assertIn("another supervisor", self.finish(self.start(), 2))
        self.state.write_text("STATUS: PAUSED owner")
        self.assertIn("PAUSED", self.finish(proc))
        self.assertTrue((self.root / "helper-stopped").exists())
        self.assertEqual((self.root / "calls").read_text().count("called"), 1)

    def test_offer_allows_summary_then_stops(self):
        proc = self.start("""
Path('applications.csv').write_text('id,status\\nA1,OFFER\\n')
time.sleep(1)
Path('OWNER.md').write_text('summary')
""")
        self.assertIn("OFFER", self.finish(proc))
        self.assertEqual((self.root / "OWNER.md").read_text(), "summary")

    def test_timeout_and_interrupt(self):
        proc = self.start("signal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(60)",
                          "--cycles", "1", "--timeout", "1")
        self.assertIn("timed out", self.finish(proc, 1))
        proc = self.start("Path('ready').touch()\ntime.sleep(60)")
        self.wait_for("ready")
        proc.terminate()
        self.assertIn("INTERRUPTED", self.finish(proc, 130))


if __name__ == "__main__":
    unittest.main()
