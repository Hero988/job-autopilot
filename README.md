# job-autopilot

Give your agent a CV and describe the jobs you want. It finds openings, checks the full advert,
rewrites the CV for each suitable vacancy, applies through one local browser or an advertised
application address, tracks proof and manages your job mailbox until you receive an offer.

**[New here? Read the plain-English guide](START-HERE.md)** for an example search, what you
control, privacy considerations and how to try a sample before granting live access.

**[Copy the start prompt](GOAL.md)** into a shell-capable agent in a fresh, private folder.
Attach your CV and change the example job line. A reference vacancy and history are optional.
The prompt authorizes real applications and standard application terms. Edit those permissions
if you want narrower limits.

## How it works

The agent understands your preferences, reads the advert, writes the CV and operates the site.
Local Python commands handle repeatable work and keep state across sessions. You need a running
agent with permission to access the campaign files, network and local browser. The scripts alone
do not provide a language model. Your agent provider may process personal information and
charge for usage.

- **Discovery** ranks leads from public feeds, employer boards and saved alerts. You can describe
  any field, work pattern or location. Source coverage varies. The agent checks pay, location,
  eligibility and required qualifications before it queues a vacancy.
- **Tailoring** creates a fresh PDF and Word CV with evidence for each rewritten claim. The
  original stays intact. The renderer checks citations, figures, contact fields and exported
  text. The agent must check the meaning of the claims. It also writes application answers
  and cover letters.
- **Applications** use the employer's permitted route, guest access or site accounts with unique
  passwords and email aliases. Workers share a persistent Chrome profile and use separate tabs.
  Each takes a job through proof of submission. Conflicting claims and uploads of another
  job's generated CV are blocked.
- **Human input** stays in one list in `OWNER.md`. A missing detail holds just the affected jobs.
  One answer releases every linked job once all its questions are resolved. The agent keeps
  working on other jobs. A short-lived browser link lets you complete checks from another PC.
- **Mail** includes acknowledgements, interview requests, assessments, rejections, bounces,
  offers and cleanup. Replies require approval of the exact draft and recipient. Interviews,
  scored assessments, identity checks and offers stay with you. The agent never accepts an offer.
- **Recovery** keeps an uncertain submission out of the queue even after a crash. Workers check
  the portal and mailbox for proof. An offer recorded in the tracker blocks new submissions
  before the lead updates the summary. An action already sent to a site cannot be recalled.

## Set up once

Use Linux with Python 3.10 or later, venv, Git, system Chrome or Chromium and Xvfb. Remote
handoff uses x11vnc, noVNC, websockify, GNU timeout and cloudflared. Setup checks the machine,
installs [Python dependencies](requirements.txt) locally and attempts to install missing tools.
PyMuPDF is an AGPL dependency. Use a private OS account for one candidate. Their Chrome profile,
mail credentials and optional earlier profile live under their home directory.

The agent runs setup. To prepare a campaign yourself, start in an empty folder.

```bash
git clone --depth 1 https://github.com/Hero988/job-autopilot .autopilot
bash .autopilot/scripts/setup.sh --cv "/path/to/CV.pdf" --target "Remote support jobs in the UK"
```

PDF, DOCX and UTF-8 text are supported. For a scan the agent must verify the transcription.
Use `setup.sh --offline` to create only local files without installing packages or checking mail.
Keep this folder outside any shared or public repository. Setup tells Git to ignore the whole
campaign by default, including uploaded files. This cannot protect already tracked files,
forced commits or cloud backups. Share only the project link.

A connected job mailbox can be reused. Otherwise sign in once when asked. Use
`bash .autopilot/scripts/setup.sh mail` for a Gmail app password or
`bash .autopilot/scripts/setup.sh google` for [Gmail OAuth](guides/gmail-api.md).
Credentials go in `~/.config/job-autopilot/mail.env`. Keep passwords out of chat. If you have
a connected Gmail tool instead, the agent can use it within the same boundaries while setup is
pending. Optional Reed or Adzuna keys go in `~/.config/job-autopilot/jobs.env`.

## Keep it running

In a continuous chat, answer questions while the agent works. Without continuous turns, use
the [optional runner](guides/runner.md) with a configured noninteractive agent. For example, in
a prepared campaign with a local Codex CLI configured for the required access,

```bash
python3 .autopilot/scripts/run.py -- codex exec --skip-git-repo-check -
```

The runner invokes the agent in cycles, watches for owner answers in `INBOX.md`, retries failed
cycles with backoff and stops on pause or offer. Keep the host awake and the process running.
Only run one lead. It never schedules a second copy of itself. Access restrictions, expired
logins, third-party site rules and human verification can limit progress.

From the campaign folder you can check progress or stop work without waiting for a chat turn.

```bash
python3 .autopilot/scripts/campaign.py brief
python3 .autopilot/scripts/track.py today
python3 .autopilot/scripts/campaign.py pause "owner requested"
```

Use `campaign.py resume` only when you want to restart a paused campaign, then restart your
agent or runner. A confirmed offer ends the search. Anyone with a browser handoff link has full
control of the logged-in browser until it expires. Send it privately and end it promptly with
`browser.py unshare`.

## Existing campaigns

Upgrade between runs. Back up the campaign privately, including its original CV and local state.
Fast-forward `.autopilot` if possible. If you have an older clone with different history,
move just `.autopilot` to a private backup outside the campaign and clone the project again
into `.autopilot` using the command above. Never merge an older copy into a public fork.
Run `bash .autopilot/scripts/setup.sh --offline` and install the new
requirements with `.venv/bin/python -m pip install -r .autopilot/requirements.txt`. Compare your
campaign's AGENTS.md with [the method](templates/campaign/AGENTS.md) and bring over the new
version, retaining any owner-specific instructions. Setup preserves a pre-existing method.

Old CSV headers are supported. The first tracker write adds worker and CV fields. Check
`campaign.py brief` for uncertain attempts, then follow [recovery](guides/applying.md).
Preserve old proof and unresolved browser tabs. On resume, review any legacy waiting jobs,
refresh expired dates and build search.json from the current target. Never restore an old
approval for a different message or candidate.

## Test locally

From the repository root as an unprivileged user on Linux,

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
```

Use system Chromium, Xvfb and x11vnc for full coverage. The tests use temporary campaigns,
synthetic candidates, local HTTP fixtures, isolated browsers and a simulated tunnel.
They cover the whole submission path, lost acknowledgements, workers racing for the same job,
human input across restarts, approved replies, attachment checks, handoff cleanup and offer stops.
They never need your Gmail credentials, a model subscription or a real employer.

See the [design notes](DESIGN.md) and [contribution guide](CONTRIBUTING.md). The detailed guides cover
[search](guides/search.md), [applying](guides/applying.md), [CVs](guides/cv.md),
[forms](guides/forms.md), [browser handoffs](guides/browser.md) and [mail](guides/email.md).
The project is [MIT licensed](LICENSE).
