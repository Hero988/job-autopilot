# Design notes

Why job-autopilot is built the way it is. Not read by campaigns.

## Current design

The candidate supplies the source CV and the jobs they want. A shell-capable agent makes
judgements about fit, evidence, language, consent and employer messages. Local commands make
those judgements durable. The design supports an interactive goal or a supervised sequence
of agent invocations. Each invocation can recover from the local files.

- **One application per vacancy.** Discovery and tracking share URL matching, keeping vacancy
  identifiers and browser routes. The agent resolves company and role collisions. A locked
  tracker assigns one worker at a time. Before submission, the worker records a durable
  SUBMITTING row with the CV hash. No local transaction can be atomic with an external
  employer's server. An ambiguous attempt therefore stays parked until positive evidence
  resolves it. An explicit offer in either state file stops further claims.
- **Role-specific writing.** The agent rewrites and prioritises evidence after checking the
  advert. The source remains immutable. Both CV formats are rendered from the same plan and
  checked by extracting the result. Each application has its own files. This replaces the
  old restriction to headline edits. The agent still checks facts and visual layout.
- **Minimal interruption.** Ask for required unknowns as they arise. Each reusable fact key
  can link to several jobs. When all answers are recorded, sync releases the affected jobs.
  Review the answer against each advert before applying. Consent, tests and personal actions
  stay separate. Only reuse earlier profile facts for a verified matching candidate.
- **Continuity.** The optional supervisor runs a command provided by the owner. It watches
  the campaign status, bounds worker time, retries failures with backoff and wakes on new
  owner replies. The agent acknowledges processed lines. Durable send records protect replies
  and applications from replay. Preserve the private work directory across restarts.
- **Mailbox.** The sweep keeps a fixed lookback floor and labels completed messages. The
  scripts bind outgoing application mail to the active worker's recorded attachment. Each
  reply needs approval of the specific draft and recipient, with a fingerprint to detect
  edits. Conclusive bounces are excluded from submission totals.
- **Local browser.** The shared Chrome process must own the configured profile and port.
  Display control is time-limited, with a watchdog and a separate timeout. The password
  travels in the private link fragment. The owner can complete checks while other tabs
  continue working.
- **Regression testing.** The suite uses temporary campaigns and local services. It includes
  a browser submitting a real multipart upload to a local employer, a lost result, recovery
  using a simulated Gmail acknowledgement and an offer that stops another worker.

The [campaign method](templates/campaign/AGENTS.md) describes the operating instructions.

## Remaining limitations

Site restrictions, account checks and candidate-only steps vary by employer. Public sources
may go offline or return incomplete adverts. The agent must respect site terms, verify the
destination and preserve the target criteria. Public handoff tunnels have no uptime guarantee.
The agent needs a working host, permissions and an available model. The number of suitable
jobs and each employer's decisions determine the outcome.
