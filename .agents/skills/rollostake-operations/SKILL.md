---
name: rollostake-operations
description: Run RolloStake results-and-learning reviews, the `/stake` full weekly workflow, or the pending-count `update` workflow while preserving each stage's scope.
metadata:
  internal: true
---

# RolloStake Operations

After the mandatory harness context command, read `docs/AGENT_START_HERE.md`
for repository orientation, write boundaries, safe checks, and failure
recovery. The sections below select the authorized branch;
`WEEKLY_AGENT_HANDOFF.md` owns the complete full-weekly commands and audit.

## Results and Learning Without Picks

Use this mode when Rollo asks to update, study, analyze, or understand the
completed week's results and excludes coming-week picks. It is a limited
operation, even when few picks remain pending.

1. Verify final scores from current external sources and settle only eligible
   completed singles and Parlays. Include `python scripts/paper_comparison.py pending`
   in the exact result-verification scope so paper-only forecast matches also
   receive verified scores through the scoped importer. An elapsed result
   window is not final-status evidence. Preserve future and still-live records.
2. Report Low Risk, High Risk, and Parley separately: wins, losses, pushes,
   hit rate, amount staked, P&L, ROI, live bank, and pending count.
3. Analyze meaningful splits by market, selection and line, odds bucket,
   predicted-probability/calibration bucket, quality, league, and active context
   layers. Explain the main wins and losses, including whether injury, team
   news, rotation, rest, fatigue, or European scheduling was material.
4. Study friend cards only as secondary aggregate structure evidence when they
   are available and in scope.
5. Record an evidence-backed decision to retain or change a rule. Do not force
   a model change from a small sample or claim performance improvement before
   later picks settle.

Stop after the review. Do not fetch the next slate, refresh odds, fit
predictions, preview or publish a card, or rebuild the dashboard unless Rollo
separately requests those stages.

## Weekly `/stake` Workflow

Use this overview when the user types `/stake` or asks for weekly predictions.
Read `WEEKLY_AGENT_HANDOFF.md` completely and execute its ordered sequence,
date variables, completion criteria, final-card audit, validation, and harness
handoff. That document is the single source of truth for the full workflow.

The non-negotiable gates are verified settlement, refreshed completed domestic
history with adequate promoted-team coverage, a scoped domestic slate, zero
unresolved relevant UEFA matches, complete squad/news evidence (including
valid zero-injury coverage rows), exact-league model fits, current predictions,
executable and coherent Polymarket prices, a fresh immutable preview, and zero
publication blockers. Stop at the first failed gate and report the exact
records involved.

## `update` Workflow

When the user says `update` without narrowing the scope, do this sequence. If
the user asks for results/learning and excludes picks, use the mode above and
do not enter this pending-count branch.

1. Check git status.

```powershell
git status -sb
```

2. Import/settle completed results only.

Include `python scripts/paper_comparison.py pending` in the current exact
fixture scope before external final-score verification and the scoped CSV
import. This includes paper-only forecast matches; future and still-live
fixtures remain pending. See `docs/PAPER_COMPARISON.md` for the contract.

```powershell
python scripts\import_match_results.py match_results.csv
```

Verify new final scores against current external sources before adding them to
the import file. The importer must skip any match whose final-result window has
not passed in Macau time. Settled history must show match played/kickoff date,
never settled/import date.

3. Study friend cards from the repo folder.

```powershell
python scripts\study_external_card.py friend_cards
```

4. Count remaining pending picks.

```powershell
@'
import sqlite3
from config.paths import DB_PATH
conn = sqlite3.connect(DB_PATH)
count = conn.execute("SELECT COUNT(*) FROM picks WHERE status='pending'").fetchone()[0]
conn.close()
print(count)
'@ | python -
```

5. If pending picks are `2` or more, rebuild the card and dashboard.

   IMPORTANT — what "rebuild" actually does: `scripts\rebuild_card.py` re-renders the
   dashboard AND regenerates the official risk-band picks and parley slips.
   It preserves every pending pick until normal settlement. A refresh only adds
   picks on unused matches up to the band's total card ceiling. Existing Parley
   slips remain intact; new slips avoid existing and new card exposure.
   It does NOT fetch fixtures, odds, squads, or refit the model. Report this as
   "rebuilt card + dashboard (pick regeneration included), no fetch/refit".
   A literal dashboard-render-only request does not authorize this command.

```powershell
python scripts\rebuild_card.py --preview output\card-review.json
```

Audit the preview before `--publish-reviewed output\card-review.json`.
Odds/predictions older than 6 hours block publication. If refresh is outside
the requested update scope, report the blocker; do not relabel stale inputs.

6. If pending picks are fewer than `2`, fetch/find next-week fixtures and odds, then rebuild predictions.

```powershell
$UpcomingFrom = 'YYYY-MM-DD'
$UpcomingTo = 'YYYY-MM-DD'
$UefaFrom = 'YYYY-MM-DD'
$UefaTo = 'YYYY-MM-DD'
python scripts\update_historical.py --dry-run
python scripts\update_historical.py
python scripts\fetch_weekly_fixtures.py --from-date $UpcomingFrom --to-date $UpcomingTo
python scripts\import_uefa_context.py --from-date $UefaFrom --to-date $UefaTo --upcoming-from $UpcomingFrom --upcoming-to $UpcomingTo --dry-run
python scripts\import_uefa_context.py --from-date $UefaFrom --to-date $UefaTo --upcoming-from $UpcomingFrom --upcoming-to $UpcomingTo
python scripts\fetch_squad_depth.py --dry-run
python scripts\fetch_squad_depth.py
python scrapers\browser_news_scraper.py --dry-run
python scrapers\browser_news_scraper.py
python main.py --skip-scrape --no-fatigue --predictions-only
python scripts\scrape_polymarket_full.py --days 7 --dry-run
python scripts\scrape_polymarket_full.py --days 7
python scripts\rebuild_card.py --preview output\card-review.json
```

Codex audits the preview, then uses `--publish-reviewed output\card-review.json`.

Never use `--create-missing` unless the user explicitly asks. Preserve every
pending pick until normal settlement, including matches that have not kicked
off. Add new picks only on unused matches within the risk band's total card
ceiling; new Parley slips must avoid all pending single and Parley matches.

7. Report High Risk, Low Risk, and Parley separately with record, P&L, ROI, bank, and remaining pending count.
