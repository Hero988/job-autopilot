# What is Job Autopilot?

Job Autopilot is an open-source toolkit that lets an AI agent run a job search for you.
You give it your CV and describe the work you want. It can find suitable vacancies, write a
different CV for each one, apply, and check your job mailbox for what happens next.

**You run it with your own AI agent on a Linux computer.** Anyone can download the
[code](https://github.com/Hero988/job-autopilot) without a GitHub account. The project includes
instructions and tools for the agent. You supply the computer, the AI service and your own
mailbox. Your agent or hosting provider may charge for use.

## What a search looks like

Here is an example of a search you could give the agent.

> Find permanent, fully remote customer support roles open to people living in Ireland.
> I can work weekdays. Exclude sales jobs and roles that require travel to an office.

The agent reads full adverts and checks your requirements. A listing marked “remote” that
requires two days a month in the office would be a poor match. If an employer needs someone
to handle email enquiries, the agent can bring your experience answering customer emails
to the top of your CV. It must leave out any software, results or qualifications you haven't
confirmed. It saves fresh PDF and Word copies and leaves your original alone.

If three forms ask for your notice period and the agent doesn't know it, it asks you once.
It continues with other suitable jobs while it waits. When you answer, it can return to
those three forms. You can start with an empty job mailbox and no previous applications.

## What it can do with your permission

| The agent can handle | You stay responsible for |
| --- | --- |
| Search employer sites, job boards and email alerts. Check eligibility and avoid duplicates. | Set your requirements and provide missing facts. |
| Write application answers and cover letters from your experience. Fill forms in a local browser. | Check accuracy, especially your first tailored CV. Complete identity checks, CAPTCHAs and personal assessments. |
| Create job-site accounts, accept standard terms, submit forms and send new applications to advertised addresses. | Decide how much permission to give before starting. Handle signatures and contracts. |
| Track confirmations, flag delivery failures, organise job mail and draft replies. | Approve the exact recipient and message before any reply. Schedule and attend interviews. |
| Stop new applications when it verifies an offer by email, including a conditional offer. | Decide whether to accept, negotiate or decline. |

The agent looks for a receipt or confirmation page. If a form times out after submission,
it checks the portal and mailbox before considering another attempt. The tracker helps you
see what was sent and which jobs still need attention.

## Try it at your own pace

1. **Look around first.** Read the [start prompt](GOAL.md). For a local test with fictional
   candidates, follow [Test locally](README.md#test-locally). No real CV, mailbox or paid
   model is needed for those tests.
2. **Prepare a private workspace.** Use a Linux machine with Git, Python 3.10 or later,
   venv, Chrome or Chromium and Xvfb. Choose a trusted AI agent that can run terminal
   commands, read and write files, access the internet and control the browser.
   [Setup instructions](README.md#set-up-once) cover the dependencies.
3. **Choose the permissions.** The default prompt authorises **real applications** and
   mailbox management. Read it before use. To review a sample first, use a separate request
   such as the one below in a fresh chat, before starting a live search.
4. **Start when ready.** Open a fresh private folder in your agent. Attach a PDF, DOCX or
   text CV, copy the [start prompt](GOAL.md) and change the job description and permissions.
   Include any salary, location or hours you care about. Connect your own job mailbox when
   prompted. Enter credentials privately in your terminal.
5. **Keep the computer and agent running.** Answer in chat, or use the optional
   [unattended runner](guides/runner.md). With the runner, read requests in `OWNER.md` and
   add answers to `INBOX.md`. You can [pause the search](README.md#keep-it-running)
   at any time. A pause cannot recall a submission already sent.

### A sample request before giving live access

> Use only the CV and job advert I attach. Show me how you would tailor the CV and explain
> which details support each change. List any missing facts. Do not visit websites, access
> email, create accounts, upload files or submit anything. Stop after showing me the draft.

This is an instruction for your agent. The test suite above uses simulated employers and mail.

## What stays private?

Share the project link. Keep your campaign folder, browser profile, credentials, answers,
application history and documents private. A dedicated job mailbox and separate computer
login help keep unrelated information out of reach. Gmail access can include reading,
sending and moving mail to Trash. Anyone with a temporary browser handoff link can control
the signed-in browser until it expires. End sharing as soon as the check is complete.

Your AI provider may process the files and messages the agent reads. Employers receive
information you submit, and websites may save partially filled forms. AI can make mistakes.
Use only permitted application routes. Coverage varies by country and employer, some sites
require manual steps, and no tool can guarantee an interview or offer.

[View the project](README.md) · [Get the start prompt](GOAL.md) · [Read the MIT licence](LICENSE)
