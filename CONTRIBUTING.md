# Contributing to Job Autopilot

Start with a fresh fork of the public repository. Keep the source checkout separate from
your private campaign. Use [the local tests](README.md#test-locally) to reproduce an issue
with fictional candidates and local services.

## Reporting a problem

Include your operating system, Python and browser versions, the command you ran with
example values, the expected result and what happened. Check every line before posting.
Use addresses such as `candidate@example.test` and fictional employers.

Never attach a real CV, mailbox message, application record, screenshot of a filled form,
browser handoff link, account file or raw log. Describe sensitive problems privately to the
maintainer before posting details publicly.

## Proposing a change

1. Make a focused change. Update the relevant guide and campaign template if behaviour changes.
2. Add a regression test with synthetic data. Keep tests independent of real employers and
   credentials. Check what happens after an interruption if the change can send or submit.
3. Run the test suite and `git diff --check`. Inspect the staged changes and your Git author
   address for private details before pushing.
4. Explain the problem, how you tested the fix and any remaining limitations in the pull request.
