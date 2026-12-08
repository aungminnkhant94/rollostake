---
name: rollostake-pstack
description: Apply Poteto's pstack verification and handoff workflow to RolloStake engineering tasks, from bug reproduction or a small feature through review, dependent PRs, or pickup by another agent. Follow the repository's operations skill for weekly cards and results.
---

# RolloStake pstack

Use this workflow for engineering and review. Start with [AGENTS.md](../../../AGENTS.md)
and the [agent guide](../../../docs/AGENT_START_HERE.md). They control
authorization, worktrees, ownership and handoff. The [operations skill](../rollostake-operations/SKILL.md)
controls live results and cards.

## Plan the work around a check

1. Record the task ID, actual assignee, base commit, owned paths, expected
   result, and how a reviewer can prove it. Put that brief in the authorized
   issue or handoff. For read-only work, report evidence from the exact
   revision and finish there.
2. Start coding in the task's worktree. Reproduce a bug or measure the
   baseline before changing it. For new behavior, name the public entry point
   and the observable result. Break dependent work into changes that each end
   with a passing check. Make the smallest change that explains the result.
3. Run the relevant check against the changed artifact. Read upstream
   [Prove It Works](references/prove-it-works.md) when choosing evidence and
   [Test Behavior, Not Implementation](references/test-behavior-not-implementation.md)
   when writing or evaluating a regression check.

## Verify in the task worktree

Choose evidence that matches the changed behavior. Use existing tests and
fixtures. Keep database experiments on disposable copies.

| Change | Evidence |
| --- | --- |
| Settlement, odds matching, or affordability | Reproduce the boundary case through the relevant entry point using a fixture or temporary SQLite database. Check the affected rows and a neighboring case that should keep its old behavior. |
| Dashboard rendering | Render from disposable data, serve the output on localhost, and exercise the changed path in the browser. Capture the resulting behavior. |
| Paper comparison or performance | Compare the same frozen inputs and scope. Save enough output to rerun the comparison. Check that any performance-only change returns equivalent results. |
| Documentation or skills | Check links, commands and the diff. Use the validation rules in the agent guide. |

For a coding diff, also check for live or generated records. Run this from the
task worktree, replacing `<base-sha>` with the commit recorded in the task.

```powershell
python .agents/skills/rollostake-pstack/scripts/check_coding_diff.py --base <base-sha>
git diff --check <base-sha>
```

The first command reports known operational artifacts in commits since the
task base, in staged and unstaged changes, and among unignored files. It is
read-only. Use the
repository's publication review before sending a diff to GitHub.

## Coordinate, review, and hand off

- Give each authorized worker a bounded task, an owned path list, and a
  separate branch and worktree. Independent changes target the agreed main
  baseline. Base a dependent PR on its parent branch only when it actually
  needs that change. After a parent lands or its relevant diff changes, check
  the child's base and rerun affected checks before review.
- Record the exact revision, commands run, observed results, and unresolved
  blockers. Have the reviewer verify the diff and relevant proof on that
  revision. When a later edit changes the reviewed behavior, repeat the
  affected checks on the new revision. Respect the project's Git publication,
  merge, and live-operation authorization.
- For pickup, read the issue or last handoff, inspect the branch and diff,
  identify the first missing check, and resume there. Recheck inherited
  claims when the inputs or code have changed, or the prior evidence is
  missing. Use the canonical harness for the live handoff.

The project workflow adapts Lauren Tan's
[pstack v0.15.51](https://github.com/cursor/plugins/tree/aa9d1dfec8a1e0a24e6cd71fb4f85d8ce66e75cb/pstack),
including its verified handoff and dependent-PR playbooks. The two upstream
principles in `references/` are verbatim and covered by the [MIT license](references/LICENSE).
