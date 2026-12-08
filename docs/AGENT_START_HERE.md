# RolloStake Agent Start Here

Start here to take over a RolloStake task from any agent or AI tool. Follow
startup, check who owns the work, then select the authorized workflow.

## 1. Authority and document map

Use the narrowest authoritative source for the question:

| Need | Source of truth |
|---|---|
| Shared user, scope, and personal-context rules | `C:/Users/aungm/.agents/AGENTS.md` |
| Repository scope, harness protocol, and operating boundaries | `AGENTS.md` |
| Current assignments, prior decisions, and next action | [Live harness](../.harness/HANDOFF.md) in the operations checkout |
| Implemented versus intended behavior and known gaps | `PROJECT_SPEC.md` |
| Full weekly execution and card audit | `WEEKLY_AGENT_HANDOFF.md` |
| `/stake`, `update`, and results-only routing | `.agents/skills/rollostake-operations/SKILL.md` |
| Active thresholds and stake policy | `config/settings.json` |
| SQLite schema and migrations | `models/core.py` |
| Actual operational state | `data/rollo_stake.db` |
| Generated dashboard behavior | `dashboard/generator.py` |
| Executable regression behavior | `tests/` |

Current code, settings, schema, and tests establish what the repository does.
`PROJECT_SPEC.md` records the approved contract and labels gaps. Generated
`dashboard/index.html` is an output artifact; change persistent dashboard
behavior in `dashboard/generator.py`.

## 2. Mandatory startup

The operations checkout on this machine is `C:/Users/aungm/Desktop/rollostake`.

1. Read the shared instruction hub outside the repository. If the host cannot
   access it, get the applicable rules from the coordinator.

   ```powershell
   Get-Content -LiteralPath C:\Users\aungm\.agents\AGENTS.md -Raw
   ```

2. Load the shared harness state as the first repository command. Any agent
   with access to the operations checkout can read it.

   ```powershell
   python -m rollo_harness.cli context --path 'C:/Users/aungm/Desktop/rollostake'
   ```

   Codex adds `--agent codex-sol` and Kimi Code adds `--agent kimi-k3`. Use the
   operations path even from a linked worktree. Agents without access to the
   operations checkout or CLI get the current handoff, task brief, and pinned
   Git revision from the coordinator before editing. A copy of `.harness` in
   Git describes the state at the time of that commit.

3. Bootstrap personal context when its MCP tool is available. Continue without
   inventing personal facts when it is unavailable.

4. Read `AGENTS.md`, then this file. Read `WEEKLY_AGENT_HANDOFF.md` only for a
   full weekly prediction run. Read `PROJECT_SPEC.md` when reviewing behavior,
   changing implementation, or documenting a gap.

5. Inspect repository state before editing or writing live data:

   ```powershell
   git status -sb
   git log -5 --oneline
   git diff --stat
   ```

   Existing modifications belong to the user or a prior agent. Preserve them.

Startup is complete when the agent can state the current branch, dirty files,
latest harness handoff, requested scope, and the next authorized write.

## Parallel work and takeover

For pstack task planning, verification and dependent PRs, use the
[RolloStake pstack skill](../.agents/skills/rollostake-pstack/SKILL.md).

1. **Check ownership in the operations checkout.** Read the
   [latest handoff](../.harness/HANDOFF.md) and relevant
   [decisions](../.harness/DECISIONS.md) there. Before claiming or taking over
   work, check the full in-progress list. The context screen shows only one
   current task, and a queued task still needs an agent to execute it.

   ```powershell
   $Ops = 'C:/Users/aungm/Desktop/rollostake'
   python -m rollo_harness.cli task list --status in_progress --path $Ops
   git -C $Ops worktree list
   git -C $Ops status -sb
   git -C $Ops ls-remote --symref origin HEAD 'refs/heads/*'
   ```

2. **Give each task one owner and an explicit scope.** The coordinator records
   the assigned agent's name, scope, owned paths or outputs, dependencies, and
   acceptance checks in the task brief. For distributed coding work, use a
   GitHub issue for the brief and progress when GitHub coordination is
   authorized. Keep live operational details in the operations checkout.
   Link the issue from the harness when the task is tracked there. Confirm
   the assignment before editing.
   The CLI currently accepts only `codex-sol` and `kimi-k3` as writer IDs.
   For any other agent, the coordinator records start, result, and handoff
   using the coordinator's own ID and names the agent that did the work.
   Coordinate overlapping paths before work begins.

3. **Use one branch and worktree per coding task.** Select a reviewed base SHA
   that contains the task's dependencies and record the intended PR base. Check
   remote refs before assuming the default branch contains the latest work.
   Give each agent a separate checkout path. For a new Codex task, use
   `C:/Users/aungm/.codex/worktrees/<task>/rollostake` on `codex/<task>` and
   attach it to the chat. Check the new checkout's branch, HEAD, and status
   before editing. Git starts that checkout from the selected commit. Edits
   that exist only locally require a scoped, reviewed handoff before another
   task can depend on them.

4. **Assign one live writer at a time.** An explicitly assigned owner runs
   live writes from the operations checkout. Other agents can review code,
   gather evidence into task-specific output paths, or run tests against
   fixtures and isolated SQLite snapshots. Keep the live database, result CSV,
   generated dashboard, and mutable harness files out of coding diffs. A linked
   worktree has local copies of those tracked files. The harness resolves
   `.harness` per checkout and has no concurrent-write lock. Point startup,
   task, and handoff commands at `$Ops` and take turns with commands that
   update harness state. For authorized weekly work, use the allocation in the
   [decision log](../.harness/DECISIONS.md) and the
   [weekly sequence](../WEEKLY_AGENT_HANDOFF.md).

5. **Hand back evidence the next agent can use.** Return the task ID, assignee,
   branch, available base and result SHAs, changed paths, checks, and next
   action or blocker. Share a scoped local diff or commit with a teammate on
   this machine. If Git publication is authorized, a draft PR can carry the
   code and evidence for agents on other machines. The coordinator verifies
   and integrates the result. Follow the completion procedure below to record
   the handoff at `$Ops`.

## 3. Select exactly one workflow

| User request | Authorized branch | Main reference |
|---|---|---|
| “Review,” “audit,” “explain,” or “what happened?” | Read-only inspection; no settlement or regeneration | `AGENTS.md` scope rules |
| Results and learning, explicitly without new picks | Verify finals, settle eligible records, analyze three tracks, then stop | Operations skill, results-only section |
| A named stage such as fixtures, odds, news, or settlement | Run only that stage and its validation | Relevant CLI `--help` plus `PROJECT_SPEC.md` |
| `update` without narrower wording | Use the pending-count branch | Operations skill, update section |
| `/stake`, “this week’s picks,” or full weekly predictions | Complete gated weekly sequence | `WEEKLY_AGENT_HANDOFF.md` |
| Documentation or instruction edit | Change only the authorized docs/instructions | This file and `AGENTS.md` |
| Dashboard visual inspection | Serve existing HTML; do not regenerate picks | Dashboard QA below |
| Administrative void of an invalid pick | Preserve the audit row and supply evidence and reason | `scripts/void_pick.py --help` |

Never promote a limited request into the weekly workflow. Reading a workflow
does not authorize running it.

## 4. Safe baseline checks

These checks are read-only and are useful before any operational decision.

### Database integrity and live counts

```powershell
@'
import sqlite3
from config.paths import DB_PATH

conn = sqlite3.connect(DB_PATH)
print("database", DB_PATH)
print("quick_check", conn.execute("PRAGMA quick_check").fetchone()[0])
print("pending_singles", conn.execute(
    "SELECT COUNT(*) FROM picks WHERE status='pending'"
).fetchone()[0])
print("pending_parleys", conn.execute(
    "SELECT COUNT(*) FROM parley_slips WHERE status='pending'"
).fetchone()[0])
print("latest_fixture", conn.execute(
    "SELECT MAX(kickoff) FROM matches"
).fetchone()[0])
print("latest_odds", conn.execute(
    "SELECT MAX(scraped_at) FROM odds"
).fetchone()[0])
print("latest_prediction", conn.execute(
    "SELECT MAX(calculated_at) FROM predictions"
).fetchone()[0])
conn.close()
'@ | python -
```

Expected evidence is `quick_check ok` plus counts and timestamps that agree
with the intended operation. A clean command exit without those values is not
enough.

### CLI truth

Before relying on a remembered flag, run the CLI help:

```powershell
python main.py --help
python scripts\update_historical.py --help
python scripts\fetch_weekly_fixtures.py --help
python scripts\import_uefa_context.py --help
python scripts\fetch_squad_depth.py --help
python scrapers\browser_news_scraper.py --help
python scripts\scrape_polymarket_full.py --help
python scripts\rebuild_card.py --help
python scripts\import_match_results.py --help
python scripts\void_pick.py --help
```

## 5. State ownership and write boundaries

| Artifact | Meaning | Normal writers | Important boundary |
|---|---|---|---|
| `data/rollo_stake.db` | Live operational state | Import, fetch, fit, odds, settlement, and reviewed publication commands | Serialize writers; run `PRAGMA quick_check` after material writes |
| `match_results.csv` | Portable verified score input | Human or agent after external score verification | A CSV row is not proof that a score is final |
| `data/uefa_context_weekly.json` | Reviewed European observation artifact | Live UEFA context import | Dry run must report zero unresolved relevant matches first |
| `data/team_context.json` | Manual and derived team context | UEFA/context workflow | Preserve unrelated manual entries |
| `data/team_news_weekly.json` | Portable current news artifact | News workflow | Missing feed data is not evidence of a healthy squad |
| `team_news_coverage` in SQLite | Proof of a per-team source check, including zero reported injuries | News workflow | A zero-row check is valid only when this coverage record is fresh |
| `data/external_card_profile.json` | Aggregate friend-card structure | `study_external_card.py` | Never copy its selections into official picks |
| `output/card-review*.json` | Immutable draft and input fingerprint | `rebuild_card.py --preview` | Review the file; never edit it to bypass blockers |
| `dashboard/index.html` | Generated static dashboard | Reviewed publication or explicit render workflow | Inspecting it does not authorize regeneration |

Commands with `--dry-run`, `--preview`, reports, SQL `SELECT`, Git inspection,
and dashboard serving are normally read-only. Commands without those guards
may write the database or generated artifacts. Confirm the selected workflow
before running them.

## 6. Date and time rules

- User-facing kickoffs use `Asia/Macau` (UTC+8).
- Database rows may contain Macau-local strings or UTC ISO strings. Use
  `utils.match_resolver.parse_kickoff_utc()` and `format_kickoff_local()`.
- Do not compare or display kickoff strings by slicing them.
- A score can be imported only after the 105-minute final-result window and
  external confirmation that the match is final.
- A weekly run uses one domestic window and one UEFA observation window. Record
  all four dates before fetching so dry-run and live commands use identical
  scope.

Example PowerShell variables:

```powershell
$UpcomingFrom = 'YYYY-MM-DD'
$UpcomingTo = 'YYYY-MM-DD'
$UefaFrom = 'YYYY-MM-DD'
$UefaTo = 'YYYY-MM-DD'
```

`$UpcomingFrom` and `$UpcomingTo` bound the coming domestic slate. `$UefaFrom`
and `$UefaTo` must cover the intervening Champions League, Europa League, and
Conference League round, including matches still scheduled before the affected
domestic fixtures. A scheduled relevant UEFA match is a blocker, not a reason
to shrink the observation window.

## 7. Operational sequence ownership

The full weekly sequence lives only in `WEEKLY_AGENT_HANDOFF.md`. That document
owns the order, completion criteria, card audit, validation, and report. The
operations skill owns the `update` branch and results-only branch.

Key irreversible boundaries:

1. Score verification precedes settlement.
2. Domestic fixture scope precedes the UEFA relevance query.
3. Zero unresolved relevant UEFA matches precedes the live UEFA import.
4. Validated completed domestic history precedes model fitting.
5. Validated complete squads and reviewed news precede model fitting.
6. Exact-league model fitting precedes current odds import.
7. Odds dry run with executable, coherent prices precedes live odds import.
8. A fresh preview and evidence review precede publication.
9. Publication precedes dashboard QA and final reporting.

When a boundary fails, stop at that boundary. Preserve already completed
earlier stages and report the exact records that block continuation.

## 8. Result settlement details

1. Query pending singles and Parley legs.
2. Verify every candidate final against a current external score source.
3. Match the exact teams, competition, kickoff, and source fixture ID.
4. Add or correct only verified rows in `match_results.csv`.
5. Run:

   ```powershell
   python scripts\import_match_results.py match_results.csv
   ```

6. Confirm imported, skipped, and future-skipped counts.
7. Query the affected pick IDs, result rows, Parley state, and bank totals.
8. Run `PRAGMA quick_check`.

An explicit unknown historical fixture ID must fail closed; it must not remap
to a newer same-team fixture. An invalid official pick is voided through
`scripts/void_pick.py <pick-id> --reason "<evidence-backed reason>"`, not by
deleting or manually rewriting history.

## 9. Card review details

For every proposed single in the preview, verify:

- exact fixture and future Macau kickoff;
- exact market meaning and supported line;
- one single per match and no pending exposure overlap;
- fresh executable Polymarket ask rather than a midpoint;
- acceptable spread and logical coherence with related markets;
- model probability, implied probability, edge, band, quality, and stake;
- required adjustment-layer evidence;
- current squad, injury, suspension, rotation, rest, and UEFA context;
- learned loss traps and football-context contradictions; and
- live bank affordability.

For every proposed Parley, verify every leg independently, then verify one leg
per match, no overlap with singles or other slips, allowed odds bands, and
available Parley bank. Fewer picks is a valid outcome. An empty card is valid
when the gates reject every candidate.

Immediately before recommending or publishing a bet, refresh the executable
price. A stale quote, missing book, wide spread, incoherent related price, or
large dashboard-to-market movement makes the recorded price and edge
non-actionable.

## 10. Dashboard QA

Serve the existing generated dashboard through localhost:

```powershell
python -m http.server 8000 --directory dashboard
```

Check desktop and mobile widths. Verify the Low Risk and Parley tabs;
pending cards; placed odds; separate histories; Macau dates; Parley leg
results; and uncovered-fixture pagination. Stop the temporary server after QA.
Browser inspection is read-only and does not authorize card regeneration.

## 11. Failure recovery

| Observable failure | Classification | Bounded recovery |
|---|---|---|
| ESPN multi-day scoreboard returns HTTP 400 | Source/API format | Use the repository's daily-request collectors; do not fabricate fixtures |
| Direct ESPN host returns HTTP 403 | Edge blocking | Use the documented `site.web.api.espn.com` mirror already implemented |
| UEFA dry run reports unresolved matches | Expected gate | List exact matches and stop before fitting, odds, preview, and publication |
| Squad dry run has missing or undersized rosters | Incomplete evidence | Keep the previous snapshot and stop the live replacement |
| Browser news source is unavailable | Tool/source unavailable | Use the implemented direct or manual fallback, then assess completeness |
| Odds dry run has unresolved fixtures | Resolution failure | Fix aliases or source mapping; keep `--create-missing` off |
| Odds book is missing, wide, or incoherent | Non-executable price | Reject the selection; do not substitute midpoint odds |
| League fit fails or a fixture team is uncovered | Model/data failure | Retry once with broader real exact-league history; exclude only unsupported fixtures and continue other eligible candidates |
| Forecast has UNKNOWN/FALLBACK/UNAVAILABLE eligibility | Missing model evidence | Recompute from real history; preserve existing pending picks |
| Goal market uses a quarter/split line | Unsupported settlement | Exclude that selection; evaluate supported markets on the remaining candidates |
| Preview reports stale inputs or blockers | Publication gate | Refresh the relevant input, create a new preview, and review again |
| Explicit result ID is unknown | Identity mismatch | Investigate the source ID; never use team-name fallback silently |
| `file://` dashboard navigation is blocked | Browser restriction | Serve the existing dashboard with temporary localhost |

Record each recovery as: `STEP | FAILURE TYPE | EVIDENCE | FIX | OUTCOME` in
the harness handoff summary. Do not repeat a failed recovery unchanged.

## 12. Validation by task type

| Task | Minimum validation |
|---|---|
| Documentation/instruction edit | Read rendered text, verify links and commands, run `git diff --check`, validate changed skill |
| Focused code fix | Targeted tests, compilation, diff check, and state-specific proof |
| Settlement | Affected rows, performance totals, Parley state, and DB quick check |
| Full weekly run | Full tests, compilation, DB quick check, final-card audit, reports, and desktop/mobile QA |
| Git publication | Staged diff, credential scan, target branch confirmation, push result, and remote hash |

Passing tests do not prove live data freshness. Successful scraping does not
prove match resolution or executable odds. A generated preview does not prove
that a human or agent reviewed its football evidence.

Reviewed publication and result import also maintain the isolated conservative
probability paper comparison. See [PAPER_COMPARISON.md](PAPER_COMPARISON.md)
for evidence, failures, coverage, costs and the four-week review checkpoint.

## 13. Git publication when explicitly authorized

Git publication is a separate external action. The user must ask for it.

1. Confirm the target remote and branch:

   ```powershell
   git remote -v
   git branch --show-current
   git status -sb
   ```

2. Review every intended path and keep unrelated runtime files out of the
   commit:

   ```powershell
   git diff --name-status
   git diff
   git diff --check
   ```

3. Stage explicit paths, then review the staged snapshot:

   ```powershell
   git add -- <explicit-paths>
   git diff --cached --name-status
   git diff --cached
   ```

4. Check the staged snapshot for credentials, tokens, cookies, browser data,
   private URLs, and unexpected databases or generated artifacts. Remove any
   unsafe path from the index before committing.

5. Commit with a message that describes the verified outcome. Push only the
   confirmed branch:

   ```powershell
   git commit -m "<verified change>"
   $Branch = git branch --show-current
   git push origin $Branch
   ```

6. Verify the remote hash rather than trusting the push message:

   ```powershell
   $LocalHead = git rev-parse HEAD
   $Branch = git branch --show-current
   $RemoteHead = (git ls-remote origin "refs/heads/$Branch" | ForEach-Object { ($_ -split '\s+')[0] })
   "local=$LocalHead"
   "remote=$RemoteHead"
   ```

Publication is complete only when the hashes match and `git status -sb` shows
the expected remaining local changes. Never claim dirty working-tree files are
on GitHub merely because the branch commit matches.

## 14. Completion and handoff

After substantial work, the supported writer records `task done` for completed
queued work and runs `handoff` as the final repository action. The coordinator
uses its own ID to record work from agents without a writer ID. Example for
Codex acting as the writer.

```powershell
python -m rollo_harness.cli handoff --agent codex-sol --path 'C:/Users/aungm/Desktop/rollostake' --summary "<verified outcome>" --next "<next action>"
```

Use `--status blocked` when the same external gate prevents continuation. The
summary must state what changed, which stages did not run, validation evidence,
and whether anything was committed or pushed. Record material outcomes in
personal context after the repository handoff when the connector is available.

Do not push Git changes unless Rollo explicitly asks. A matching local and
remote commit does not mean dirty working-tree changes were pushed.

## Glossary

- **Fixture:** one scheduled domestic or UEFA match in `matches`.
- **Prediction:** saved model probabilities and adjusted lambdas; not a bet.
- **Candidate:** priced model output under consideration; not official.
- **Preview:** fingerprinted review artifact; no database/dashboard write.
- **Official pick:** reviewed single saved to `picks` by publication.
- **Parley:** separate multi-leg slip stored in `parley_slips` and
  `parley_legs`.
- **Range C / High Risk:** higher-odds singles with a separate bank.
- **Range D / Low Risk:** tighter-odds singles with a separate bank.
- **Executable price:** current top-of-book price that can actually be bought.
- **Midpoint:** indicative probability between bid and ask; not an executable
  official price.
- **Context evidence:** saved adjustment-layer state used to prove the model
  had the required information.
- **Loss trap:** learned or hard-coded shape excluded after poor settled
  evidence.
- **Pending exposure:** any unsettled single or Parley match that new cards
  must avoid.
