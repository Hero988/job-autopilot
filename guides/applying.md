# Applying for one vacancy

Run in the campaign folder. Use `.venv/bin/python .autopilot/scripts/X.py` for the commands below.
Keep one worker on a job until it has proof, a genuine owner request, a terminal outcome or an
uncertain submission.

## Claim and check fit

1. `track.py take --by NAME` returns the oldest available job or null. Use
   `track.py claim ID --by NAME` for a specific job, a resolved WAITING row or a renewed
   claim. Give each concurrent worker a unique name. Renew before two hours. If refused, move on.
2. Verify the complete advert, employer, work location, eligibility and closing date per
   [search](search.md). Compare the requisition and recruiter against the tracker and earlier
   acknowledgements. A duplicate or failed criterion gets
   `track.py set ID SKIPPED --by NAME --note "criterion: reason"`.
3. Use the employer's permitted route in your own tab as described in [browser](browser.md).
   Read what the next click does. Some boards send the stored CV as soon as you press Apply.
   Prefer per-application uploads. Never replace a shared CV while another job could use it.
4. Use guest access when available. Otherwise `track.py acct get SITE`, then
   `track.py acct new SITE --url URL` if needed. Use a distinct site key per employer or tenant.
   Check the login domain before filling the password from secrets/accounts.json inside code.
   Suppress exceptions that might echo credentials. If the site rejects plus aliases, set
   `--email` to the verified plain address. For expected email codes, use
   `mail.py codes --minutes 15 --to ALIAS` and check sender and timing. Never log the code.

## Prepare and fill

- Read accessible pages for required answers before asking the owner anything. Avoid sending a
  form just to discover its next step. For a required unknown, use the owner procedure below.
- Write a tailored CV following [cv.md](cv.md) once the job looks viable. Preserve the source
  and compare the rendered version against the actual evidence. Respect any owner restriction
  on rewriting. If an old campaign lacks `cv/original.*`, copy its verified original to that name.
- When requested, write a specific cover letter or application email in `letters/ID.txt`. Mention
  the role, explain the match with concrete examples from the CV and address the employer's
  actual needs. Follow any word limit. Keep examples, responsibility and results accurate.
- Inspect and fill standard controls per [forms.md](forms.md). Use Playwright for custom
  widgets and navigation. Verify the employer, origin, role and application ID before entering
  data. File uploads may leave the machine immediately. Review after autofill and after each
  step. Check country, exact email, phone, dates, currency, salary units, CV and every declaration.
  Decline optional marketing. Prefer a neutral opt-out for demographic questions.
- Write ordinary motivation and experience answers from evidence. Use the owner's own approved
  wording where relevant. Check the rules of the task. The owner performs tests and unaided work.
  Never infer current student status from a finished degree or an employer relationship from an
  omitted CV entry. Leave optional unknowns blank. Use only permissions that cover the exact terms.
- If a technical problem occurs **before submission**, try a second permitted route. If that
  also fails, `track.py set ID FAILED --by NAME --note "what failed"`. Retry only after resolving
  the cause. To return unstarted work before a cycle ends, use
  `track.py set ID QUEUED --by NAME --if-status WORKING`.

## Human input without stalling the queue

Use `campaign.py brief` for outstanding questions. For facts shared across applications, reuse
the exact same key, scope and wording. For example,

```bash
campaign.py ask A12 --by helper1 --fact 'notice=What is your notice period?' --fact 'nights=Can you work overnight shifts?'
```

This parks A12. The lead asks once in chat or OWNER.md. After an actual response run
`campaign.py resolve notice --answer "two weeks"`. Jobs with outstanding questions stay parked.
If the answer rules a job out, skip it on recheck. For a corrected answer reconcile the existing
entry in PROFILE.md, keeping the fact key. Keep `questions.json` with the campaign.

Use `track.py set ID WAITING --by NAME --note "CHECK: employer and check"` for a human
verification. Use APPROVE for a specific consent, TEST for an owner-only assessment or ASK
for a one-off question. Run `campaign.py sync`. Close tabs that are safe to recreate. Preserve
non-recoverable tabs privately. Send the lead any new questions and take the next job.
For handoff follow [browser.md](browser.md). The owner completes the check, you control submission.

## One final action

1. Review the final page. Run `cv.py verify ID ORIGINAL` for a tailored CV. Confirm the attached
   version and recheck campaign status. Cancel if the owner stopped or an offer arrived.
2. Immediately before the first action that could send the application, run
   `track.py begin ID --by NAME --cv cv/ID/CV.pdf` with the actual attached path. It records
   the file hash and moves the row to SUBMITTING. Only a **fresh successful** command from
   this attempt permits one click or send. A refusal, lost command result or previously saved
   SUBMITTING status never grants permission to repeat it.
3. For an email application run the `mail.py send` step in the [email procedure](email.md)
   with the advertised recruitment address. The same begin covers it. For a web form click once. Save one proof in evidence/ or record the acknowledgement
   message ID. A screenshot must actually show success. For email use the confirmed send ID
   and check for bounces later.
4. `track.py set ID SUBMITTED --by NAME --method ats --email ADDRESS --confirmation PROOF`.
   Use the real method, address and proof. Close your tab. Report one line to the lead.

## Interrupted or ambiguous results

`track.py recover` returns abandoned pre-submit claims to the queue after two hours. It also
lists uncertain results, including possible attempts in legacy trackers. Check `track.py show ID`
for the worker and evidence. Check mail, Sent, protected tabs and the employer portal. Preserve
unresolved tabs. A timeout, missing receipt, blocked page or CAPTCHA after clicking is inconclusive.

- If confirmed, record the proof with the original worker name, then continue from the actual
  stage. Preserve a later interview, rejection or offer when processing an old receipt.
- Only if there is positive evidence the application was never sent use
  `track.py reconcile ID --by NAME --not-sent "specific evidence"`. That releases the job for
  another attempt. The agent must verify the evidence. Never retry just because time elapsed.
- Otherwise leave the row untouched, keep a required human action above the managed section
  in OWNER.md and continue with other applications. Revisit when evidence arrives.
- A verified email delivery failure is BOUNCED. It leaves the submitted count and stays out
  of the automatic queue.

## Playwright tips
- List the form once: `page.locator("input:not([type=hidden]), textarea, select").evaluate_all(...)`
  returning each label, required flag and value. Don't print whole page text.
- Upload: `set_input_files(path)` on `input[type=file]` (hidden ones too), or
  `page.expect_file_chooser()` around the button click.
- Custom dropdowns: click, type, wait for the option, click it, read the value back. Iframes:
  `page.frame_locator(...)`. Prefer `get_by_label`/`get_by_role` over CSS.
- Any "autofill from CV" can invent dates or rows: compare each row with the CV.
- Pace like a person; hammering a site gets accounts blocked.

## ATS field guide
- **Workday** (`*.myworkdayjobs.com`): account per employer (`acct new workday-<employer>`); five bad
  logins lock you out for 30 minutes. "Autofill with Resume", then fix My Experience (missing
  employers, wrong dates). Check the country; some tenants require a title. "How did you hear" is a
  two-level menu; use `data-automation-id` selectors. After email activation, open the job URL fresh
  and click Apply, then Sign In. No edits after submitting.
- **Greenhouse**: guest; may email a code before submit.
- **Lever**: one page, guest; "Current location" needs a picked suggestion; occasional hCaptcha.
- **Ashby**: guest; autofills from the CV, so check every field.
- **SmartRecruiters**: one-page guest flow; the country-code button and City combobox need picked
  options; consent is mandatory.
- **Workable, BambooHR, Pinpoint, Breezy, JazzHR, Recruitee, Personio, Teamtailor**: one-page guest
  forms; read all custom questions first; a CAPTCHA on Submit is common. Teamtailor "Connect" is a
  talent pool, not an application.
- **iCIMS**: account per employer, iframe, many pages. **Taleo**, **SuccessFactors**, **Tribepad**,
  **Eploy**: account per employer, profile or screening questions first. **Oracle Recruiting Cloud**:
  email sign-in, then a one-time code.
