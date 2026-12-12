# One shared Chrome

All web work happens in **one headful Google Chrome** on a virtual display. Its persistent profile
(`~/.local/state/job-autopilot/chrome-profile`) keeps site logins. Every agent connects to it over
CDP and works in its own tabs. The owner can watch and control it from any PC through a share link.

`scripts/browser.py` manages it. Run it as `python3 .autopilot/scripts/browser.py <command>`.

```bash
python3 .autopilot/scripts/browser.py start       # idempotent; safe to run before every task
python3 .autopilot/scripts/browser.py status      # running?, tabs, Chrome start time, restarts, share
python3 .autopilot/scripts/browser.py tabs        # tab IDs and hosts only
python3 .autopilot/scripts/browser.py close ID    # close a tab by id (works on frozen tabs too)
python3 .autopilot/scripts/browser.py share       # private link shown once, --minutes 1–60
python3 .autopilot/scripts/browser.py unshare     # end the owner link
python3 .autopilot/scripts/browser.py stop        # everything down; only when the campaign stops
```

`start` detaches, so Chrome outlives your shell. Closing the last tab does not quit Chrome.

## Parallel use
Several workers use the browser **at the same time**, each in its own tabs. There are no turns
and no "sole browser worker".

## Connecting with Playwright
Run browser code with `./.venv/bin/python` (setup.sh installed Playwright there; system `python3`
has no Playwright). Do **not** run `playwright install`: you connect to the system Chrome and never
launch one.

```python
import sys
sys.path.insert(0, ".autopilot/scripts")
import browser
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    b, ctx = browser.connect(p)          # starts Chrome if needed; ctx holds the saved logins
    page = browser.new_tab(ctx, "https://jobs.example.com/apply/123")   # background tab
    tid = browser.target_id(ctx, page)   # save this (e.g. in work/<ID>.tab)
    page.wait_for_load_state()
    page.fill("#email", "candidate@example.com")
    b.close()                            # disconnects only; Chrome and the tab stay

# a later script (a new process):
with sync_playwright() as p:
    b, ctx = browser.connect(p)
    page = browser.find_tab(ctx, tid)    # None if the tab is gone
    page.click("text=Continue")
    page.close()                         # close YOUR tab when the job is done
    b.close()
```

Rules (checked on this machine):
- **Each script is a new process.** A `Page` object dies with it. Save `browser.target_id(ctx, page)`
  and get the tab back with `browser.find_tab(ctx, id)`. **Never pick tabs by URL or title**:
  other agents have tabs on the same sites. Never close or navigate a tab you didn't open.
- **Disconnect with `b.close()`**: on a CDP connection it only disconnects. Never kill Chrome.
- **Open tabs with `browser.new_tab`, not `ctx.new_page()`.** `ctx.new_page()` and
  `new_tab(..., background=False)` jump to the front and take over the owner's view.
- **Background tabs are automatable** (fill, click, type). Some clicks take about 1.5 s longer;
  don't bring the tab forward. Screenshots of hidden tabs can time out: use
  `page.screenshot(path=..., timeout=15000)` once, and if it fails save
  `page.inner_text("body")` to a `.txt` file instead. Either is proof; don't retry in a loop.
- **Don't trust `document.visibilityState`.** Playwright makes every tab report `visible`.
- Never print cookies, storage state or tokens. Strip query strings from URLs you log.

## Hand a check to the owner
Before submission, collect CAPTCHAs, sign-ins, SMS and identity checks as `CHECK:` requests.
Keep working on other jobs. Close a blocked tab if the form can be reopened, otherwise preserve
its tab ID privately. After a submit attempt, keep the application in `SUBMITTING` until reconciled.

1. When the owner is available, claim the first waiting job and prepare the form. Bring it to the
   foreground with `browser.handoff_tab(ctx, page)`. For a new window, pass its URL instead.
2. Run `python3 .autopilot/scripts/browser.py share --minutes 15` for one session covering the
   batch. Choose 1–60 minutes. The clock starts as soon as the tunnel starts, including setup.
   Keep the returned link and expiry together. A second call shows only the expiry. If the link
   was lost, `unshare` first and create a fresh one.
3. Give the owner the complete link in private chat, including the fragment after `#`. Name the
   sites and checks, explain that the link gives full control of the signed-in browser until
   the stated expiry, and ask them to complete each check and reply "done" without clicking
   Submit. Never save the link in notes, logs or files. Without a private live channel, have
   the owner run the share command in their own terminal and open the link there.
4. Work in background tabs. Leave handoff tabs untouched until the owner replies. Confirm the
   result, then raise the next tab. If completing a check might itself submit, review the
   application and run `track.py begin` **before** handing over that check.
5. End sharing with `browser.py unshare` as soon as the owner finishes, cancels or pauses.
   Verify each outcome. If still unsent, follow [applying.md](applying.md) for the final review,
   `track.py begin` and submission. For a job already in `SUBMITTING`, check the portal and email
   for proof without submitting again.

An expiring SMS code in a flow the owner started needs attention now. Share only when the owner
can act. Free tunnels can drop. If disconnected, end the old session and make a new link.

## Never
- **Never solve or bypass a CAPTCHA or bot check automatically.** No solver services, no
  clicking the checkbox from code, no retry loops or new tabs to dodge a check.
- **Never launch a second browser**: no `p.chromium.launch()`, no other Chrome, no headless copy,
  no harness browser tool. Logins live only in the shared profile. Never write your own CDP client.
- Never leave your tabs open when you finish a job, and never close other agents' tabs.
- Never run `browser.py stop` while other agents may be working.

## When things go wrong
- **`connect` fails after 30 s with a list of tabs:** one tab is hung (frozen page or open dialog)
  and blocks every agent. If it is yours, `browser.py close ID`; otherwise tell the lead.
  `connect(p, timeout=...)` takes milliseconds.
- **Chrome restarted.** Restored tabs have new IDs and may have lost form data. Reopen unsent
  work from the advert. For uncertain submissions, check the portal and acknowledgements first.
  A timeout or missing email cannot establish that an application failed.
- **Port or display already occupied.** Leave unrelated processes alone. Select an unused
  `JOBS_CDP_PORT` or `JOBS_DISPLAY` consistently for every worker. If the profile lock belongs
  to another host, leave it in place. The helper uses Linux `/proc` to check process ownership.
- **Startup failed.** Check the private machine logs in `~/.local/state/job-autopilot/logs/`.
  Coordinate any restart with all workers. Remote sharing also needs GNU `timeout` from coreutils.
- **Signed out of a site:** sign in again in the shared Chrome; a human check goes to the batch.
- **`share` fails:** it prints the reason (logs as above). `unshare` also stops processes left by
  an interrupted share. If cloudflared gets no tunnel, retry in a few minutes.
