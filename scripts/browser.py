#!/usr/bin/env python3
"""browser.py - ONE local headful Chrome shared by every agent and helper on this machine.
Python 3.8+, standard library only for the CLI; the importable helpers need Playwright.

Chrome runs on a virtual display (Xvfb, plus openbox if installed) and keeps its profile (logins)
in ~/.local/state/job-autopilot/chrome-profile. Closing the last tab does not quit it; after an
unexpected exit, the next start/connect relaunches it with the last tabs (new ids) and says so on stderr. Agents connect over CDP; the owner can see and
control the same browser from any PC through `share`. Prints JSON; never prints cookies, and the VNC
password only inside the share URL (which goes to the owner in chat, never into a file).

  python3 browser.py start                 start Xvfb + Chrome if not running (idempotent, detached)
  python3 browser.py status                running?, tabs, Chrome start time, restarts, share + expiry
  python3 browser.py tabs                  list tabs: id and origin only
  python3 browser.py close ID [ID..]       close tabs by id
  python3 browser.py close --all           close every tab, leaving one about:blank
  python3 browser.py stop                  stop share, Chrome (gracefully), window manager, Xvfb
  python3 browser.py share [--minutes 60]  remote view+control link (noVNC over a cloudflared quick
                                           tunnel); expires in 1-60 min; link printed only once
  python3 browser.py unshare               stop x11vnc, websockify, cloudflared (also strays of ours)

Env: JOBS_DISPLAY (:77) JOBS_CDP_PORT (9333) JOBS_VNC_PORT (5977) JOBS_WS_PORT (6077)
     JOBS_STATE_DIR (~/.local/state/job-autopilot)

Python helpers (agent code):
  sys.path.insert(0, ".autopilot/scripts"); import browser
  browser.connect(playwright, timeout=30000) -> (b, context)   starts Chrome if needed; context = the
                                                       profile; Fail listing the tabs if a hung tab blocks it
  browser.new_tab(context, url, background=True) -> Page   new tab that does not steal focus
  browser.handoff_tab(context, url_or_page) -> Page    URL: own new window, in front, for the owner;
                                                       Page: activated and raised where it is (state kept)
  browser.target_id(context, page) -> id               save it: every script is a new process
  browser.find_tab(context, id) -> Page or None        your tab again, by id (never pick tabs by URL)
  Disconnect with b.close() (disconnects only; Chrome keeps running). Close only your own tabs.
"""
import contextlib, fcntl, io, json, os, re, secrets, shutil, signal, socket, string, subprocess, sys, tarfile, time
import urllib.error, urllib.parse, urllib.request

STATE = os.path.abspath(os.path.expanduser(os.environ.get("JOBS_STATE_DIR") or "~/.local/state/job-autopilot"))
PROFILE, LOGS = os.path.join(STATE, "chrome-profile"), os.path.join(STATE, "logs")
BJSON, SJSON, PWFILE = (os.path.join(STATE, n) for n in ("browser.json", "share.json", "vncpass"))
DISPLAY = os.environ.get("JOBS_DISPLAY", ":77")
PORT, VNC, WS = (int(os.environ.get(k, d)) for k, d in
                 (("JOBS_CDP_PORT", 9333), ("JOBS_VNC_PORT", 5977), ("JOBS_WS_PORT", 6077)))
CDP = f"http://127.0.0.1:{PORT}"
XSOCK = "/tmp/.X11-unix/X" + DISPLAY.lstrip(":").split(".")[0]
W, H = 1600, 1000
NOVNC_URL = "https://github.com/novnc/noVNC/archive/refs/tags/v1.6.0.tar.gz"
SHARE_PROCS = (("watchdog", "_watchdog"), ("cloudflared", "cloudflared"), ("websockify", "websockify"),
               ("x11vnc", "x11vnc"))
OPENBOX_RC = """<?xml version="1.0"?><openbox_config xmlns="http://openbox.org/3.4/rc">
<focus><focusNew>yes</focusNew><followMouse>no</followMouse></focus>
<applications><application class="*"><maximized>yes</maximized></application></applications>
<keyboard><keybind key="A-Tab"><action name="NextWindow"/></keybind></keyboard>
<mouse><context name="Client"><mousebind button="Left" action="Press"><action name="Focus"/><action name="Raise"/>
</mousebind></context><context name="Titlebar"><mousebind button="Left" action="Press"><action name="Focus"/>
<action name="Raise"/></mousebind><mousebind button="Right" action="Press"><action name="ShowMenu">
<menu>client-list-combined-menu</menu></action></mousebind></context></mouse>
</openbox_config>"""  # minimal on purpose: no root menu, so a share link can't open a terminal


class Fail(Exception):
    pass


def out(obj, code=0):
    print(json.dumps(obj, indent=2))
    sys.exit(code)


def load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def private(path, text):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text)


@contextlib.contextmanager
def locked(name):
    """Serialize lifecycle changes. When both locks are needed, always take share first."""
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    os.chmod(STATE, 0o700)
    with open(os.path.join(STATE, name + ".lock"), "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        yield


def save(path, obj):
    private(path + ".tmp", json.dumps(obj, indent=2))
    os.replace(path + ".tmp", path)


def rm(*paths):
    for p in paths:
        with contextlib.suppress(OSError):
            os.unlink(p)


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def tool(name, *extra):
    """Executable on PATH, else the first existing extra location."""
    return next((c for c in [shutil.which(name)] + [os.path.expanduser(e) for e in extra]
                 if c and os.access(c, os.X_OK)), None)


def alive(pid, name):
    """pid exists, is not a zombie, and its command line contains name (guards against pid reuse)."""
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            cmd = f.read()
        with open(f"/proc/{int(pid)}/stat") as f:
            state = f.read().rsplit(")", 1)[1].split()[0]
    except (OSError, TypeError, ValueError, IndexError):
        return False
    return state != "Z" and name.encode() in cmd


def args_of(pid):
    try:
        if not pid or int(pid) <= 0 or os.stat(f"/proc/{int(pid)}").st_uid != os.getuid():
            return []
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            return os.fsdecode(f.read()).rstrip("\0").split("\0")
    except (OSError, ValueError, TypeError):
        return []


def owns_port(pid, port):
    """Check that the process holds the actual loopback listener before trusting it."""
    try:
        with open("/proc/net/tcp") as f:
            listeners = {"socket:[" + fields[9] + "]" for fields in map(str.split, f)
                         if fields[1] == f"0100007F:{port:04X}" and fields[3] == "0A"}
        if not listeners:
            return False
        path = f"/proc/{int(pid)}/fd"
        for fd in os.listdir(path):
            with contextlib.suppress(OSError):
                if os.readlink(os.path.join(path, fd)) in listeners:
                    return True
    except (OSError, ValueError, TypeError):
        pass
    return False


def chrome_flag(pid, flag):
    # Chromium on Linux may flatten its command line into one process title.
    args = args_of(pid)
    return flag in args or (len(args) == 1 and f" {flag} " in f" {args[0]} ")


def our_chrome(pid):
    return chrome_flag(pid, f"--user-data-dir={PROFILE}") and alive(pid, "chrom")


def our_display(st):
    argv = args_of(st.get("xvfb_pid"))
    return len(argv) >= 2 and os.path.basename(argv[0]) == "Xvfb" and argv[1] == DISPLAY


def proc_start(pid):
    """Start time (epoch) of a running process, from /proc; None if unknown."""
    try:
        with open(f"/proc/{int(pid)}/stat") as f:
            ticks = int(f.read().rsplit(")", 1)[1].split()[19])
        with open("/proc/stat") as f:
            boot = next(int(l.split()[1]) for l in f if l.startswith("btime "))
    except (OSError, TypeError, ValueError, IndexError, StopIteration):
        return None
    return boot + ticks / os.sysconf("SC_CLK_TCK")


def kill(pid, name, wait=10):
    if pid == os.getpid() or not alive(pid, name):
        return False
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGTERM)  # Chrome treats SIGTERM as a normal quit (profile saved)
        if not until(lambda: not alive(pid, name), wait, 0.2):
            os.kill(pid, signal.SIGKILL)
    return True


def spawn(args, log, mode="ab", env=None):
    """Start fully detached (own session), so it survives the calling shell."""
    os.makedirs(LOGS, mode=0o700, exist_ok=True)
    with open(os.path.join(LOGS, log), mode) as f:
        return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                start_new_session=True, close_fds=True, env=env).pid


def until(check, timeout, step=0.3):
    end = time.monotonic() + timeout
    while not check():
        if time.monotonic() > end:
            return False
        time.sleep(step)
    return True


def reach(addr):
    """Something listens on a localhost TCP port (int) or a unix socket path (str)."""
    s = socket.socket(socket.AF_UNIX if isinstance(addr, str) else socket.AF_INET)
    s.settimeout(0.5)
    try:
        return s.connect_ex(addr if isinstance(addr, str) else ("127.0.0.1", addr)) == 0
    except OSError:
        return False
    finally:
        s.close()


def http(path, method="GET", timeout=3):
    if not owns_cdp():
        raise Fail(f"No verified Chrome for this profile on CDP port {PORT}; run browser.py start")
    try:
        local = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with local.open(urllib.request.Request(CDP + path, method=method), timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError:
        raise
    except OSError:
        raise Fail("Chrome is not running (python3 browser.py start)")
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode(errors="replace")


def cdp_ok():
    try:
        return "Browser" in http("/json/version", timeout=2)
    except (Fail, OSError, ValueError, TypeError):
        return False


def pages():
    return [t for t in http("/json/list") if t.get("type") == "page"]


def lock_pid():
    """pid in Chrome's SingletonLock ("host-pid"); 0 if missing, -1 if another host's."""
    try:
        host, _, pid = os.readlink(os.path.join(PROFILE, "SingletonLock")).rpartition("-")
    except OSError:
        return 0
    return int(pid) if host == socket.gethostname() and pid.isdigit() else -1


def owns_cdp():
    pid = lock_pid()
    return our_chrome(pid) and chrome_flag(pid, f"--remote-debugging-port={PORT}") and owns_port(pid, PORT)


def start():
    with locked("browser"):
        return _start()


def _start():
    st, launched = load(BJSON), None
    if not cdp_ok():
        if reach(PORT) and not owns_cdp():
            raise Fail(f"CDP port {PORT} belongs to another process; choose an unused JOBS_CDP_PORT")
        if lock_pid() == -1:
            raise Fail("Another host owns this Chrome profile; its lock was left intact")
        os.makedirs(LOGS, mode=0o700, exist_ok=True)
        os.chmod(STATE, 0o700), os.chmod(LOGS, 0o700)
        env = dict({k: v for k, v in os.environ.items() if k != "WAYLAND_DISPLAY"}, DISPLAY=DISPLAY)
        if reach(XSOCK):
            if not our_display(st):
                raise Fail(f"Display {DISPLAY} belongs to another session; choose an unused JOBS_DISPLAY")
        else:
            st["xvfb_pid"] = spawn(["Xvfb", DISPLAY, "-screen", "0", f"{W}x{H}x24", "-nolisten", "tcp"], "xvfb.log")
            save(BJSON, st)
            if not until(lambda: reach(XSOCK), 10) or not our_display(st):
                raise Fail(f"Xvfb did not start on {DISPLAY}; see {LOGS}/xvfb.log")
        if alive(st.get("xvfb_pid"), "Xvfb") and not alive(st.get("wm_pid"), "openbox") and tool("openbox"):
            private(os.path.join(STATE, "openbox-rc.xml"), OPENBOX_RC)
            st["wm_pid"] = spawn(["openbox", "--config-file", os.path.join(STATE, "openbox-rc.xml")],
                                 "openbox.log", env=env)
        save(BJSON, st)  # so stop can clean up even if the Chrome launch below fails
        pid = lock_pid()
        if our_chrome(pid):  # running (maybe still starting) on our profile
            if not until(cdp_ok, 15):
                raise Fail(f"Chrome pid {pid} holds the profile but CDP port {PORT} does not answer; run stop")
        else:  # no lock, or a stale one left by a crash: clear it, then launch
            unclean = bool(st.get("pid"))  # browser.json survives every exit except `stop`
            rm(*(os.path.join(PROFILE, "Singleton" + n) for n in ("Lock", "Socket", "Cookie")))
            exe = tool("google-chrome") or tool("google-chrome-stable") or tool("chromium")
            if not exe:
                raise Fail("No google-chrome or chromium on PATH")
            st["pid"] = spawn([exe, f"--user-data-dir={PROFILE}", f"--remote-debugging-port={PORT}",
                               "--remote-debugging-address=127.0.0.1", "--no-first-run", "--no-default-browser-check",
                               "--password-store=basic", "--ozone-platform=x11", f"--window-size={W},{H}",
                               "--window-position=0,0", "--start-maximized", "--hide-crash-restore-bubble",
                               "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                               "--disable-backgrounding-occluded-windows",
                               "--keep-alive-for-test",  # closing the last tab or window must not quit Chrome
                               "--restore-last-session" if unclean else "about:blank"], "chrome.log", env=env)
            save(BJSON, st)
            if not until(cdp_ok, 30):
                raise Fail(f"Chrome did not open CDP on {PORT}; see {LOGS}/chrome.log")
            st["started"], launched = iso(time.time()), ("restarted" if unclean else "new")
            if unclean:
                st.update(restarts=st.get("restarts", 0) + 1, last_restart=st["started"])
        st.update(pid=lock_pid() if lock_pid() > 0 else st.get("pid"), display=DISPLAY, cdp=CDP)
        save(BJSON, st)
    res = {"cdp": CDP, "display": DISPLAY, "tabs": len(pages()), "pid": st.get("pid")}
    if launched:
        res["launched"] = launched
        res["note"] = ("Chrome had stopped unexpectedly and was started again with its last tabs reopened under NEW "
                       "ids (forms may be empty). Saved tab ids are void: find your tab again, and if you had "
                       "clicked Submit, reconcile the outcome without clicking again." if unclean else
                       "Chrome was not running; started a new one (no tabs).")
        print("browser.py: " + res["note"], file=sys.stderr)
    return res


def share_alive(sh):
    return bool(sh) and time.time() < sh.get("expires_ts", 0) and all(
        alive(sh.get(k), n) for k, n in SHARE_PROCS)


def status():
    st, sh, up = load(BJSON), load(SJSON), cdp_ok()
    on, pid = ready(sh), (lock_pid() if lock_pid() > 0 else st.get("pid"))
    t = proc_start(pid) if up and alive(pid, "chrom") else None
    return {"running": up, "cdp": CDP, "display": DISPLAY, "pid": pid if up else None,
            "started": iso(t) if t else (st.get("started") if up else None), "tabs": len(pages()) if up else 0,
            "restarts": st.get("restarts", 0), "last_restart": st.get("last_restart"),
            "share": {"active": on, "expires": sh.get("expires") if on else None}}


def close(ids, all_tabs=False):
    if all_tabs:
        keep = http("/json/new?about:blank", "PUT")["id"]
        ids = [t["id"] for t in pages() if t["id"] != keep]
    done, missing = [], []
    for i in ids:
        try:
            http("/json/close/" + i)
            done.append(i)
        except urllib.error.HTTPError:
            missing.append(i)
    until(lambda: not set(done) & {t["id"] for t in pages()}, 3, 0.1)  # closing is asynchronous
    return {"closed": done, "not_found": missing, "tabs": len(pages())}


def stop():
    with locked("share"), locked("browser"):
        return _stop()


def _stop():
    st = load(BJSON)
    stopped = _unshare()["stopped"]
    for pid in {st.get("pid"), lock_pid()}:
        if our_chrome(pid) and kill(pid, "chrom", 15):
            stopped.append("chrome")
    if os.path.join(STATE, "openbox-rc.xml") in args_of(st.get("wm_pid")) and kill(st["wm_pid"], "openbox"):
        stopped.append("openbox")
    if our_display(st) and kill(st["xvfb_pid"], "Xvfb"):
        stopped.append("Xvfb")
    rm(BJSON)
    return {"stopped": stopped, "running": cdp_ok()}


def novnc_dir():
    if os.path.isfile("/usr/share/novnc/vnc.html"):
        return "/usr/share/novnc"
    d = os.path.expanduser("~/.local/share/job-autopilot/novnc")
    if not os.path.isfile(os.path.join(d, "vnc.html")):
        with urllib.request.urlopen(NOVNC_URL, timeout=60) as r, tarfile.open(fileobj=io.BytesIO(r.read())) as t:
            ms = [m for m in t.getmembers() if "/" in m.name]
            for m in ms:
                m.name = m.name.split("/", 1)[1]
            kw = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
            t.extractall(d, members=[m for m in ms if m.name], **kw)
    return d


def public_ok(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "curl/8"}), timeout=10) as r:
            return r.status == 200 and b"noVNC" in r.read()
    except (OSError, ValueError):
        return False


def tunnel_url(pid):
    """The quick-tunnel URL from cloudflared's log; "" while waiting, None if cloudflared died."""
    with open(os.path.join(LOGS, "cloudflared.log"), errors="replace") as f:
        urls = [u for u in re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", f.read()) if "//api." not in u]
    return urls[0] if urls else ("" if alive(pid, "cloudflared") else None)


def share(minutes):
    if type(minutes) is not int or not 1 <= minutes <= 60:
        raise Fail("--minutes must be a whole number between 1 and 60")
    with locked("share"):
        return _share(minutes)


def ready(sh):
    return bool(sh.get("ready") or sh.get("url")) and share_alive(sh)


def _share(minutes):
    sh = load(SJSON)
    if ready(sh) and sh.get("share_id"):
        return {"active": True, "expires": sh["expires"],
                "note": "The link was shown once. If lost, unshare then share to get a new link."}
    _unshare()
    start()
    if not our_display(load(BJSON)):
        raise Fail("Refusing to share a display not started by this browser helper")
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # campaign folder
    exe = {"timeout": tool("timeout"), "x11vnc": tool("x11vnc"),
           "cloudflared": tool("cloudflared", "~/.local/bin/cloudflared"),
           "websockify": tool("websockify", ".venv/bin/websockify", os.path.join(root, ".venv/bin/websockify"))}
    if not all(exe.values()):
        raise Fail(f"Not installed: {[k for k, v in exe.items() if not v]} (run scripts/setup.sh); no remote view")
    for p in (VNC, WS):
        if reach(p):
            raise Fail(f"Port {p} is already in use by another program")
    web = novnc_dir()
    pw = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8))  # VNC max is 8
    sh = {"started": iso(time.time()), "share_id": secrets.token_hex(16)}
    save(SJSON, sh)
    try:
        # Arm cleanup before starting any services. During setup the watchdog waits for the share lock.
        sh["watchdog"] = spawn([sys.executable, os.path.abspath(__file__), "_watchdog", sh["share_id"]],
                               "watchdog.log")
        save(SJSON, sh)
        private(PWFILE, pw + "\n")  # x11vnc deletes it after reading ("rm:")
        sh["x11vnc"] = spawn([exe["x11vnc"], "-display", DISPLAY, "-rfbport", str(VNC), "-localhost", "-passwdfile",
                              "rm:" + PWFILE, "-shared", "-forever", "-noxdamage", "-quiet"], "x11vnc.log")
        save(SJSON, sh)
        if not until(lambda: owns_port(sh["x11vnc"], VNC), 15):
            raise Fail(f"x11vnc did not start; see {LOGS}/x11vnc.log")
        sh["websockify"] = spawn([exe["websockify"], "--web", web, f"127.0.0.1:{WS}", f"127.0.0.1:{VNC}"],
                                 "websockify.log", env=dict(os.environ, JOBS_SHARE_STATE=STATE))
        save(SJSON, sh)
        if not until(lambda: owns_port(sh["websockify"], WS), 15):
            raise Fail(f"websockify did not start; see {LOGS}/websockify.log")
        empty = os.path.join(STATE, "cloudflared-empty.yml")  # ignore any named-tunnel config on this machine
        private(empty, "")
        # A second, process-level limit closes the public tunnel even if the watchdog dies.
        exp = time.time() + minutes * 60
        sh.update(expires=iso(exp), expires_ts=exp)
        sh["cloudflared"] = spawn([exe["timeout"], "--kill-after=3s", f"{minutes}m",
                                   exe["cloudflared"], "tunnel", "--config", empty, "--no-autoupdate", "--url",
                                   f"http://127.0.0.1:{WS}"], "cloudflared.log", mode="wb")
        save(SJSON, sh)
        until(lambda: tunnel_url(sh["cloudflared"]) != "", 60, 0.5)
        base = tunnel_url(sh["cloudflared"])
        if not base:
            raise Fail(f"cloudflared gave no trycloudflare.com URL; see {LOGS}/cloudflared.log")
        if not until(lambda: not share_alive(sh) or public_ok(base + "/vnc.html"), 120, 3):
            raise Fail("The tunnel URL never served noVNC from the public side; try share again later")
        if not share_alive(sh):
            raise Fail("Share expired or stopped during setup; retry with a longer lifetime")
        sh["ready"] = True
        save(SJSON, sh)
        # noVNC reads its password from the fragment, which is not sent to HTTP servers.
        return {"url": f"{base}/vnc.html?autoconnect=1&resize=scale#password={pw}", "expires": sh["expires"]}
    except BaseException:
        _unshare()
        raise


def share_process(pid):
    """Match our argument paths, including orphans that never made it into share.json."""
    argv = args_of(pid)
    if not argv:
        return None
    names = [os.path.basename(a) for a in argv[:2]]
    pairs = set(zip(argv, argv[1:]))
    if (names[0] in ("cloudflared", "timeout") and
            ("--config", os.path.join(STATE, "cloudflared-empty.yml")) in pairs):
        return "cloudflared"
    if names[0] == "x11vnc" and ("-passwdfile", "rm:" + PWFILE) in pairs:
        return "x11vnc"
    if "websockify" in names and (f"127.0.0.1:{WS}", f"127.0.0.1:{VNC}") in pairs:
        # Ports alone could belong to an unrelated service.
        try:
            with open(f"/proc/{pid}/environ", "rb") as env:
                if os.fsencode("JOBS_SHARE_STATE=" + STATE) in env.read().split(b"\0"):
                    return "websockify"
        except OSError:
            pass
    return None


def unshare():
    with locked("share"):
        return _unshare()


def _unshare():
    sh = load(SJSON)
    stopped = []
    pid = sh.get("watchdog")
    args = args_of(pid)
    if "_watchdog" in args and ("share_id" not in sh or sh["share_id"] in args) and kill(pid, "_watchdog"):
        stopped.append("watchdog")
    for key, name in SHARE_PROCS[1:]:
        pid = sh.get(key)
        legacy = key == "websockify" and "share_id" not in sh and f"127.0.0.1:{WS}" in args_of(pid)
        if (share_process(pid) == name or legacy) and kill(pid, name, 4):
            stopped.append(key)
    for d in filter(str.isdigit, os.listdir("/proc")):
        name = share_process(int(d))
        if name and kill(int(d), name, 4):
            stopped.append("stray " + name)
    rm(SJSON, PWFILE)
    return {"unshared": True, "stopped": stopped}


def watchdog(share_id):
    """Recheck the random ID under the lock so an old timer can never end a new share."""
    while True:
        with locked("share"):
            sh = load(SJSON)
            if sh.get("share_id") != share_id:
                return
            if not ready(sh) or not our_display(load(BJSON)) or not owns_cdp():
                _unshare()
                return
        time.sleep(max(0.1, min(5, sh["expires_ts"] - time.time())))


# ---- Playwright helpers (Playwright is only imported by the caller) ----

def tab_origin(url):
    """An OAuth code, email address or session token can be in the path, userinfo, query or title."""
    try:
        p = urllib.parse.urlsplit(url)
        if p.scheme in ("https", "http") and p.hostname:
            return f"{p.scheme}://{p.hostname}"
    except ValueError:
        pass
    return "(private)"


def connect(playwright, timeout=30000):
    """(b, context) on the shared Chrome. Finish with b.close(): disconnects, Chrome stays up. timeout in ms;
    a hung tab (frozen page, open dialog) blocks every attach, so on timeout this raises Fail listing the tabs."""
    if not cdp_ok():
        start()  # prints a notice on stderr if it had to (re)launch Chrome
    try:
        b = playwright.chromium.connect_over_cdp(CDP, timeout=timeout)
    except Exception as e:
        if "Timeout" not in type(e).__name__ and "Timeout" not in str(e):
            raise
        try:
            tabs = "\n".join(f'  {t["id"]}  {tab_origin(t.get("url", ""))}'
                             for t in pages())
        except Fail as f:
            tabs = "  (" + str(f) + ")"
        raise Fail(f"Could not attach to Chrome within {timeout // 1000}s: a tab is probably hung (frozen page or "
                   f"open dialog) and blocks every agent. Tabs:\n{tabs}\nIf the hung one is yours: "
                   "python3 browser.py close ID (works on frozen tabs). Otherwise tell the lead.") from None
    return b, b.contexts[0]


def target_id(context, page):
    """The tab's id (as in `browser.py tabs`). Save it: it finds your tab again from a later script."""
    s = context.new_cdp_session(page)
    try:
        return s.send("Target.getTargetInfo")["targetInfo"]["targetId"]
    finally:
        s.detach()


def find_tab(context, tid):
    """Your tab's Page by id, or None if it is gone (closed, or Chrome restarted). Never pick tabs by URL:
    other agents' tabs on the same site match too."""
    url = next((t.get("url") for t in pages() if t["id"] == tid), None)
    if url is None:
        return None
    for p in sorted(context.pages, key=lambda p: p.url != url):  # same URL first: usually one CDP call
        with contextlib.suppress(Exception):  # a tab closing meanwhile
            if target_id(context, p) == tid:
                return p
    return None


_target_id = target_id  # old private name, still used by some campaign scripts


def _open(context, url, **opts):
    seen, cdp = set(context.pages), context.browser.new_browser_cdp_session()
    tid = cdp.send("Target.createTarget", dict(url=url, **opts))["targetId"]
    end = time.time() + 20
    while time.time() < end:
        for p in [p for p in context.pages if p not in seen]:
            seen.add(p)
            if target_id(context, p) == tid:  # other agents' new tabs show up here too
                return p, cdp, tid
        with contextlib.suppress(Exception):
            context.wait_for_event("page", timeout=300)
    cdp.detach()
    raise Fail("New tab did not appear in Playwright")


def new_tab(context, url="about:blank", background=True):
    """Open url in a new tab of the shared window without stealing focus. Returns the Page."""
    page, cdp, _ = _open(context, url, background=background)
    cdp.detach()
    return page


def handoff_tab(context, url_or_page):
    """For the owner: a URL opens in its own new maximised window in front; a Page is activated and raised
    where it is (CDP can't move a live tab to another window, and reopening would lose its state)."""
    if isinstance(url_or_page, str):
        page, cdp, tid = _open(context, url_or_page, newWindow=True)
    else:
        page, cdp = url_or_page, context.browser.new_browser_cdp_session()
        tid = target_id(context, page)
    try:
        win = cdp.send("Browser.getWindowForTarget", {"targetId": tid})["windowId"]
        for b in ({"left": 0, "top": 0, "width": W, "height": H}, {"windowState": "maximized"}):
            with contextlib.suppress(Exception):  # maximise needs a window manager; bounds cover its absence
                cdp.send("Browser.setWindowBounds", {"windowId": win, "bounds": b})
    finally:
        cdp.detach()
    page.bring_to_front()
    return page


def main(a):
    cmd = a[0] if a else None
    if cmd == "tabs":
        out([{"id": t["id"], "url": tab_origin(t.get("url", ""))}
             for t in pages()])
    if cmd == "close" and len(a) > 1:
        out(close([x for x in a[1:] if x != "--all"], "--all" in a))
    if cmd == "share":
        m = (a[a.index("--minutes") + 1] if "--minutes" in a[:-1] else "") if "--minutes" in a else "60"
        if not re.fullmatch(r"[0-9]{1,2}", m) or not 1 <= int(m) <= 60:
            out({"error": "--minutes must be a whole number between 1 and 60"}, 2)
        out(share(int(m)))
    if cmd == "_watchdog" and len(a) == 2:
        sys.exit(watchdog(a[1]))
    if cmd in ("start", "status", "stop", "unshare"):
        out(globals()[cmd]())
    print(__doc__)
    sys.exit(0 if cmd in ("-h", "--help", "help") else 2)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Fail as e:
        out({"error": str(e)}, 1)
