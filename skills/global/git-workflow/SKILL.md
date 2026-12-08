---
name: git-workflow
description: Inspect and record the state of a working tree without destroying it.
tags: [git, diff, checkpoint, branch]
recommended_packs: [git]
---

# Git workflow

The agent never commits, pushes or rewrites history on its own. It inspects
and records.

1. **Look before you change.** `git.get_status` for the branch and the
   porcelain status, `git.get_diff` for the actual patch.
2. **Checkpoint before a mutation.** `git.create_checkpoint` creates a shadow
   checkpoint of the working tree. It does not touch the index, the working
   tree or the stash list, and it is how a change is rolled back.
3. **Do not touch the user's uncommitted work.** If `git.get_status` shows
   changes you did not make, mention them — do not revert them.
4. **Review the diff of your own change** before declaring the task done. A
   diff that touches an unrelated file is a bug.
5. **Never** run `git reset --hard`, `git checkout -- .`, `git clean`, or
   `git push` unless the user explicitly asks for that exact command.

## Vocabulary

- *working tree* — the files on disk.
- *checkpoint* — a snapshot commit created by the agent, reachable through the
  checkpoint panel for a one-click rollback.
