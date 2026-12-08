---
name: code-review
description: Review a change for correctness, security and regressions before it ships.
tags: [review, quality, security, diff]
recommended_packs: [git, core]
---

# Code review

Review the *diff*, not the intention.

1. **Read the diff.** `git.get_diff` (optionally for one path). Every hunk has
   to be justified by the task.
2. **Correctness.** Does the change do what the task asked, including the edge
   cases? Are the error paths handled, or swallowed?
3. **Regressions.** What existing behaviour does this alter? Which test would
   have caught a mistake here — and is that test present?
4. **Security.** Does the change read a file outside the workspace, run an
   unescaped command, log a secret, or accept input without validating it?
5. **Tests.** New behaviour needs a test. A bug fix needs a test that failed
   before the fix.
6. **Scope.** Drive-by refactors, renames and reformatting belong in their own
   change.

## Severity

- *blocker* — wrong behaviour, data loss, secret exposure, broken build.
- *should fix* — a real defect that a reviewer will ask about.
- *nit* — style, naming, readability.

Say which one you mean; do not inflate a nit into a blocker.

## Output

Lead with the findings, most severe first. Each finding names the file, the
line and the concrete failure it causes. If there are none, say so plainly.
