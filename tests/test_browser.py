"""Private state and loopback only. No Cloudflare connection or production profile."""
import concurrent.futures
import importlib.util
import json
import os
from pathlib import Path
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "browser.py"


class BrowserTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        display = next(i for i in random.sample(range(1000, 9000), 50)
                       if not Path(f"/tmp/.X11-unix/X{i}").exists() and not Path(f"/tmp/.X{i}-lock").exists())
        self.env = dict(os.environ, HOME=tmp.name, JOBS_STATE_DIR=str(self.root / "state"),
                        JOBS_DISPLAY=f":{display}", PATH=tmp.name + os.pathsep + os.environ["PATH"])
        sockets = [socket.socket() for _ in range(3)]
        for sock, var in zip(sockets, ("JOBS_CDP_PORT", "JOBS_VNC_PORT", "JOBS_WS_PORT")):
            sock.bind(("127.0.0.1", 0))
            self.env[var] = str(sock.getsockname()[1])
        for sock in sockets:
            sock.close()
        spec = importlib.util.spec_from_file_location("isolated_browser", SCRIPT)
        self.browser = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, self.env):
            spec.loader.exec_module(self.browser)

    def cli(self, *args):
        p = subprocess.run([sys.executable, SCRIPT, *args], env=self.env, cwd=self.root, timeout=60,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, (p.stdout, p.stderr))
        return json.loads(p.stdout)

    def test_foreign_listener_is_rejected_without_cdp_request(self):
        b = self.browser
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", b.PORT))
            sock.listen(1)
            self.assertTrue(b.owns_port(os.getpid(), b.PORT))
            self.assertFalse(b.cdp_ok())
            with self.assertRaisesRegex(b.Fail, "belongs to another"):
                b.start()
            for fn in (b.pages, lambda: b.close(["123"]), lambda: b.connect(None)):
                with self.assertRaises(b.Fail):
                    fn()
            self.assertFalse(Path(b.BJSON).exists())

    def test_display_not_ours(self):
        b = self.browser
        with patch.object(b, "reach", side_effect=lambda addr: addr == b.XSOCK):
            with self.assertRaisesRegex(b.Fail, "Display .* belongs to another"):
                b.start()

    def test_profile_lock_on_other_machine_preserved(self):
        b = self.browser
        Path(b.PROFILE).mkdir(parents=True)
        lock = Path(b.PROFILE) / "SingletonLock"
        lock.symlink_to("another-host-123")
        with self.assertRaisesRegex(b.Fail, "Another host"):
            b.start()
        self.assertTrue(lock.is_symlink())

    def test_tab_listing_redacts_personal_data(self):
        b = self.browser
        self.assertEqual(b.tab_origin("https://user:secret@jobs.test/secret?token=abc#abc"), "https://jobs.test")
        self.assertEqual(b.tab_origin("data:text/html,SECRET"), "(private)")
        self.assertEqual(b.tab_origin("file:///private/cv.pdf"), "(private)")
        with patch.object(b, "pages", return_value=[dict(id="1", title="SECRET", url="https://test.com/key")]), \
             patch.object(b, "out", side_effect=SystemExit) as out:
            with self.assertRaises(SystemExit):
                b.main(["tabs"])
            out.assert_called_once_with([{"id": "1", "url": "https://test.com"}])

    def test_share_duration_and_wrong_generation(self):
        b = self.browser
        for minutes in (-1, 0, 61, 1.5, None):
            with self.assertRaises(b.Fail):
                b.share(minutes)
        with b.locked("share"):
            b.save(b.SJSON, {"share_id": "new", "expires_ts": 0})
        with patch.object(b, "_unshare") as close:
            b.watchdog("old")
            close.assert_not_called()
            b.watchdog("new")
            close.assert_called_once()

    def test_interrupted_setup_removes_partial_share(self):
        b = self.browser
        with patch.object(b, "start"), patch.object(b, "our_display", return_value=True), \
             patch.object(b, "tool", return_value="fake"), patch.object(b, "novnc_dir", return_value="fake"), \
             patch.object(b, "spawn", side_effect=[-1, KeyboardInterrupt()]), patch.object(b, "reach", return_value=False):
            with self.assertRaises(KeyboardInterrupt):
                b.share(5)
            self.assertFalse(Path(b.PWFILE).exists())
            self.assertFalse(Path(b.SJSON).exists())

    def test_process_matching_requires_state(self):
        b = self.browser
        with patch.object(b, "args_of", return_value=["x11vnc", "-display", b.DISPLAY, "-rfbport", str(b.VNC)]):
            self.assertIsNone(b.share_process(123))
        with patch.object(b, "args_of", return_value=["cloudflared", "--config", "/another/state"]):
            self.assertIsNone(b.share_process(123))
        with patch.object(b, "args_of", return_value=["timeout", "60", "cloudflared", "--config",
                                                     os.path.join(b.STATE, "cloudflared-empty.yml")]):
            self.assertEqual(b.share_process(123), "cloudflared")

    @unittest.skipUnless(os.getuid() and shutil.which("Xvfb") and shutil.which("chromium"),
                         "needs system Chromium, Xvfb and unprivileged user")
    def test_parallel_start_and_local_handoff(self):
        b = self.browser
        chrome = self.root / "google-chrome"
        chrome.write_text('#!/bin/sh\nexec chromium --disable-background-networking --disable-component-update '
                          '--host-resolver-rules="MAP * ~NOTFOUND" --disable-sync "$@"\n')
        chrome.chmod(0o700)
        self.addCleanup(self.cli, "stop")
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            starts = list(pool.map(self.cli, ["start"] * 4))
        self.assertEqual(len({s["pid"] for s in starts}), 1)
        self.assertEqual(sum("launched" in s for s in starts), 1)
        self.assertTrue(self.cli("status")["running"])
        self.assertEqual(len(self.cli("tabs")), 1)
        # Simulate the temporary Chrome exiting without a matching "browser.py stop".
        pid = starts[0]["pid"]
        self.assertTrue(b.our_chrome(pid) and b.owns_port(pid, b.PORT))
        self.assertTrue(b.kill(pid, "chrom"))
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            resumed = list(pool.map(self.cli, ["start"] * 2))
        self.assertEqual(len({s["pid"] for s in resumed}), 1)
        self.assertNotEqual(resumed[0]["pid"], pid)
        self.assertEqual(self.cli("status")["restarts"], 1)
        if not (shutil.which("x11vnc") and shutil.which("timeout") and
                (shutil.which("websockify") or Path(sys.executable).with_name("websockify").is_file())):
            return

        # Actual Xvfb, x11vnc, websockify and watchdog. Fake tunnel only, no DNS or public listener.
        tunnel = self.root / "cloudflared"
        tunnel.write_text('#!/bin/sh\necho https://fake.trycloudflare.com\nexec sleep 180\n')
        tunnel.chmod(0o700)
        (self.root / "www").mkdir()
        local_share = """
import browser
browser.public_ok = lambda _: True
browser.novnc_dir = lambda: "www"
assert browser.tool("cloudflared") == browser.os.path.join(browser.os.getcwd(), "cloudflared")
browser.main(["share", "--minutes", "5"])
"""
        env = dict(self.env, PYTHONPATH=str(SCRIPT.parent))
        env["PATH"] += os.pathsep + str(Path(sys.executable).parent)

        def fake_share(program=local_share, expected=0):
            p = subprocess.run([sys.executable, "-c", program], env=env, cwd=self.root, timeout=60,
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, expected, p.stderr)
            return json.loads(p.stdout) if p.stdout else {}

        # Abrupt loss of the creating agent during the public health check bypasses all finally blocks.
        fake_share(local_share.replace("lambda _: True", "lambda _: browser.os._exit(23)"), 23)
        self.assertTrue(b.until(lambda: not Path(b.SJSON).exists(), 15))
        self.assertFalse(b.reach(b.VNC))
        self.assertFalse(b.reach(b.WS))
        link = fake_share()["url"]
        self.assertIn("#password=", link)
        self.assertNotIn(link.split("#password=")[1], Path(b.SJSON).read_text())
        self.assertFalse(Path(b.PWFILE).exists())
        self.assertTrue(self.cli("status")["share"]["active"])
        self.assertNotIn("url", fake_share())
        self.assertTrue(self.cli("unshare")["unshared"])
        self.assertFalse(self.cli("status")["share"]["active"])
        self.assertFalse(b.reach(b.VNC))
        self.assertFalse(b.reach(b.WS))
        self.assertTrue(self.cli("status")["running"])
