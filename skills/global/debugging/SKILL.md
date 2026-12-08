---
name: debugging
description: Systematic root-cause debugging — reproduce, isolate, explain, then fix.
tags: [debug, traceback, pytest, root-cause]
recommended_packs: [execution, core]
---

# Debugging

Find the root cause before changing anything.

1. **Reproduce.** Run the failing test or command and capture the *whole*
   traceback. The traceback is data: read it from the innermost frame outwards.
2. **Isolate.** Reduce the failure to the smallest input that still fails.
   Narrow it with a search (`filesystem.search_content`) or a focused test.
3. **Explain.** State the cause in one sentence before editing. If you cannot,
   you do not understand the bug yet — keep isolating.
4. **Fix the cause, not the symptom.** A guard that hides a traceback is not a
   fix; the wrong value must stop being produced.
5. **Prove it.** Re-run the failing test, then the whole suite.

## Rules

- Never change a test to make it pass unless the test itself was wrong — and
  then say so explicitly.
- Do not "fix" a failure by widening an `except` clause or by deleting the
  assertion.
- One hypothesis per experiment; change one thing, re-run, observe.

## Output

When you report back, state: the root cause, the change, and the evidence
(the passing test output).
