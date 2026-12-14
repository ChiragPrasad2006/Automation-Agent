---
name: scheduled-automation
description: Design safe background jobs — least privilege, git worktrees for edits, timeouts and no unattended desktop control.
tags: [automation, scheduler, cron, background, safety, worktree]
recommended_packs: [automation, core]
---

# Scheduled Automation

Background jobs run **without a human in the loop**. Design them so that a
mistake is cheap, bounded and visible.

## Least privilege first

Every job declares exactly what it may do:

| Permission | Default | Grants |
| --- | --- | --- |
| `read_files` | **on** | reading files inside the workspace |
| `write_files` | off | editing files (always inside a worktree) |
| `execute_commands` | off | running commands and tests |
| `desktop_control` | off | driving the Windows desktop |
| `use_worktree` | **on** | running the edits in an isolated git worktree |

Start with `read_files` only. Grant a write or execute permission only when
the job genuinely needs it, and keep `desktop_control` off unless the job is
about the desktop — an unattended job can click the wrong window.

## Never auto-approve a sensitive action

A background job that reaches a tool that needs approval **pauses** in
`waiting_approval` and raises an `automation.notification`. It never
approves itself.

- Tier 3 (sensitive) actions — deleting or moving files — always require an
  explicit human decision.
- The user reviews the pending tool call in the Automations panel and
  approves or rejects it there.

If a job needs that kind of action every night, the action itself is the
problem: narrow the job's scope instead of widening its permissions.

## Use a git worktree for every edit

A job that writes files runs in its own worktree:

- `.agent_worktrees/<job_id>_<run_id>` on the branch
  `agent/auto/<job_id>/<run_id>`;
- the user's active working tree is **never** touched;
- the branch is preserved for review — the run's diff is in the artifact and
  in the run history.

Read-only jobs (and non-git projects) skip the worktree and read the
project root directly.

## Always bound the run

- Set a **timeout** (`timeout_minutes`) so a hung job cannot hold the
  scheduler forever.
- Set **retries** (`max_retries`) for transient failures; the scheduler
  backs off between attempts.
- Keep the prompt narrow: one job, one outcome, one report.

## Respect the GPU

Background runs are `P3_SCHEDULED` — they sit behind an interactive chat
in the priority queue, and the VRAM guard defers them when the card is
short on memory. A deferred run is not a failure: it is retried later.
Prefer a cloud profile for a job that does not need the local model.

## Triggers

- `cron` — a five-field expression (`minute hour day month weekday`).
- `interval` — a fixed number of seconds.
- `manual` — the job only runs when the user presses **Run Now**.
- `file_watch` — a debounced folder watcher; the workspace guard's ignore
  and secret rules still apply, so a secret file never triggers a job.

## Checklist before you create a job

1. Does it need write or execute permission? Can it be read-only?
2. Is the timeout set?
3. Is the prompt specific enough to produce one useful summary?
4. Does the user know a notification may ask them to approve an action?
5. If it edits code, does it run in a worktree?
