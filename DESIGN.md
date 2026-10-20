# Design notes

Why job-autopilot is built the way it is. Not read by campaigns.

## Choices
- **Local Chrome, not Browserbase.** One persistent profile under `~/.local/state/job-autopilot/`
  keeps every login. Headful Chrome in Xvfb looks like a normal browser, and it costs nothing. The
  agent and its helpers attach over CDP (Playwright `connect_over_cdp`). New tabs open in the
  background so they don't disturb a handoff.
- **Remote access: noVNC, then websockify, then a Cloudflare quick tunnel.** It needs no account,
  and the URL is random and https. The VNC password goes in the link and the share expires (60
  minutes by default). It is the same model as Browserbase Live View: the link gives full control,
  so it only ever goes into an owner ask.
- **IMAP/SMTP with an app password, not a connector.** It works in every harness. It can do all the
  management the owner wants (labels, archive, trash, drafts, send) and it shows codes that
  connectors hide. Special folders are found by flag, because UK accounts use `[Google Mail]/`.
- **Gmail API as the alternative** for accounts where Google offers no App passwords. It is free,
  and it reuses the same message building and parsing, with labels per message. The OAuth app must
  be published, not left in Testing, because Testing refresh tokens expire after 7 days. An Apps
  Script bridge was considered and dropped as an extra moving part.
- **Aliases.** Gmail plus-addressing: `you+<site>@gmail.com` reaches the same inbox, keeps
  each site's mail separate, and shows which site leaked an address. If a site rejects `+`, the
  agent uses the plain address.
- **Owner asks use the harness's own chat** (the owner's choice), not a separate tool. Built-in
  question tools that pause the run are avoided: a plain chat message keeps the agent working.
  Open questions are listed in `STATE.md`. An optional ntfy ping tells the owner to look.
- **Replies are guarded twice:** in the method, and in `mail.py`, where `reply` needs `--approved`
  with the owner's words and `send` refuses `Re:` subjects.
- **Size caps:** the method is under 1,400 words, the goal block under 2,000 characters, and each
  script is one stdlib file.

## Known limits
- Sites with heavy bot defences (Cloudflare Turnstile loops, Workday's per-employer accounts, LinkedIn)
  will sometimes need the owner. LinkedIn's terms forbid automation, so the guides keep it to
  occasional, human-paced use.
- Cloudflare quick tunnels have no uptime guarantee. If a link dies, run `share` again.
- Throughput depends on how many matching vacancies exist. The agent never relaxes `TARGET.md` to
  raise its count.
