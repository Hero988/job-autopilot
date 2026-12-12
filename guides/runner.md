# Running without an open chat

Use this optional supervisor for an agent CLI that reads its task from standard input, works
in its current directory and exits when the turn ends. You need a configured agent with shell
and file access. Check that it can work unattended with your permissions. It can submit real
applications and incur model charges, including on retries.

## Start

Initialize a campaign with your CV and target as described in the README. From that campaign
directory, replace `your-agent` and its arguments with your CLI's noninteractive command.

```bash
python3 .autopilot/scripts/run.py -- your-agent
```

Everything after `--` is a literal command and its arguments. The runner supplies a fresh
single-cycle prompt over stdin. Keep credentials out of arguments. Use your CLI's own login.
For a bounded run, insert `--cycles 1` before `--`. Even a single cycle can send applications.

Keep the process running in a durable terminal session on a machine that stays awake. Use
one lead per campaign. A second supervisor exits if the campaign lock is held. An interactive
agent in another terminal does not share this lock.

## Answer a request

The terminal announces changes to `OWNER.md`. Read the requests there, then append one answer
per line to `INBOX.md`. Include the question key or application ID so the agent knows which
request you mean. Keep earlier lines intact. For a correction, append a new line. For example,

```text
notice — I can start two weeks after accepting an offer.
A42 — I completed the assessment.
```

An edit wakes an idle supervisor. During a cycle the worker can finish its current work first.
The agent reads outstanding lines with `campaign.py brief`, handles each answer, then advances
the line cursor with `campaign.py read-through N`. After interruption it must check for prior
actions before acting on an unacknowledged line, especially a reply approval.

The runner discards the agent's stdout and stderr. It sends no messages itself. The agent
puts updates in `OWNER.md` above the managed questions. Use a private live channel for sign-ins,
codes and browser handoffs. Never put passwords, codes or share links in either file. If you
need to take control of the shared browser yourself, see [browser.md](browser.md).

## Pause, recover and stop

For a durable stop use a second terminal in the same folder.

```bash
python3 .autopilot/scripts/campaign.py pause "owner requested stop"
```

The runner stops the worker group when the campaign pauses or the state is invalid. An offer
in the tracker or state prevents another cycle and allows up to 30 seconds for a final summary.
Ctrl-C stops the supervisor and its worker group without changing campaign status. Detached
services such as the shared Chrome can survive. End an active share with
`python3 .autopilot/scripts/browser.py unshare`.

After a deliberate pause, use `python3 .autopilot/scripts/campaign.py resume` and launch the
runner again. After any interruption, reconcile uncertain submissions against evidence before
retrying. A command in progress may already have reached the employer.

The defaults are 20 minutes per agent invocation and 5 minutes between successful cycles.
Adjust with `--timeout` and `--interval` in seconds. Failures and timeouts back off from
15 seconds to 15 minutes. A cycle limit counts failed attempts too. If failures persist, check
your CLI login and permissions in an interactive session before restarting.
