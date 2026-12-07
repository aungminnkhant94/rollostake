# RolloStake Weekly Agent Handoff

This document is the reusable operating brief for any AI model or agent running
Rollo's weekly football-prediction cycle.

This sequence applies to an authorized full weekly run. For `update`, limited
operations, reviews, and instruction-only edits, use the scope rules in
`AGENTS.md`; reading this document does not authorize executing its commands.
The Codex model preference and stable harness identity are also defined there.

## Copy-Paste Prompt

```text
Run the complete RolloStake weekly workflow in
C:\Users\aungm\Desktop\rollostake.

Use the automatically loaded AGENTS.md, run its harness context command first,
then read docs/AGENT_START_HERE.md and WEEKLY_AGENT_HANDOFF.md completely. If
the RolloStake `stake` skill is available, use it. Do the work rather than only
describing a plan.

Settle only verified completed matches, learn separately from Low Risk, High
Risk, and Parley results, study any friend cards, refresh the coming seven-day
fixture slate, and identify relevant midweek UEFA matches for teams on that
slate. Do not fit or build the card until every relevant Champions League,
Europa League, and Conference League match is final. Review those matches for
scores, player minutes, rotation, injuries, suspensions, red cards, extra time,
travel, rest, and material performance evidence. Then refresh current squads,
positional depth, and team news, fit the model, dry-run and import Polymarket
odds, rebuild the official card, and rebuild the dashboard.

Do not accept the first generated card automatically. Audit every selection and
remove filler. Preserve the current stricter Low Risk rules: no SKIP picks,
minimum 55% model probability, minimum 10% edge, maximum ten picks, complete
required context evidence, and a veto when multiple football-context signals
contradict a goal-market pick. Keep the learned team-total Under 1.5 trap
separate from match-total Under 1.5. Never use unsupported quarter lines in
Asian handicaps, match totals, or team totals. Do not generate a risk-band pick
if its live bank is below the flat stake.

The weekly target is 8-10 Low Risk singles. Count Parley slips and legs
separately. Complete the input review for the scoped forecast pool before
reporting a shortfall; a small first preview is not a completed weekly run.

Rollo's EPL knowledge is useful evidence. When he identifies attacking quality,
lineup strength, tactical changes, or something he watched, compare it with the
model and sourced team news. Use a strong contradiction as a review flag or
veto; do not invent a numerical adjustment or blindly agree.

Prefer fewer well-supported picks over filling a quota. Verify that every newly
generated pick is future-dated, unique by match, backed by fresh odds, supported by the
required adjustment layers, and consistent with current squads and news. Run
the full tests, Python compilation, database integrity check, and browser QA of
the dashboard before reporting completion.

Report the final singles and parlays separately, with Macau kickoff time, exact
market meaning, odds, model probability, edge, and stake. Report Low Risk, High
Risk, and Parley records, P&L, ROI, banks, pending counts, blocked candidates,
what the system learned, what changed from the previous week, and whether the
actual hit rate improved after settlement. Never promise a win. Do not push Git
changes unless Rollo asks.
```

## Weekly Timing Gate

The weekly cycle has three distinct stages:

1. **Results and learning:** verify completed scores, settle eligible singles
   and Parlays, measure Low Risk, High Risk, and Parley separately, explain the
   main winning and losing shapes, check calibration and context evidence, and
   record an evidence-backed keep/change decision. This stage can run alone and
   does not authorize any new picks.
2. **European observation:** after the coming domestic fixture slate is known,
   identify its teams that played in the intervening UEFA Champions League,
   Europa League, or Conference League round. Wait until every relevant match
   is final, then review the score, lineup, substitutions and minutes, injuries,
   suspensions and red cards, rotation, extra time, travel, rest, and material
   performance evidence. A score alone is not enough to infer team condition.
3. **Prediction and publication:** run only when Rollo requests the coming-week
   picks. Refresh the evidence affected by stage 2 before fitting or pricing.

If any relevant European match is live, postponed, abandoned, or unresolved,
report it and stop before model fitting, odds import, card preview, or
publication. "Relevant" means a European match involving a team in the coming
domestic fixture pool; it does not require reviewing unrelated UEFA matches.

## Required Execution Order

Run from `C:\Users\aungm\Desktop\rollostake`.

Before step 1, read `docs/AGENT_START_HERE.md` and record the four date bounds
that every scoped command will reuse:

```powershell
$UpcomingFrom = 'YYYY-MM-DD'
$UpcomingTo = 'YYYY-MM-DD'
$UefaFrom = 'YYYY-MM-DD'
$UefaTo = 'YYYY-MM-DD'
```

The upcoming dates bound the domestic slate. The UEFA dates cover the complete
intervening Champions League, Europa League, and Conference League round,
including scheduled matches before the affected domestic kickoffs. Do not
shrink the UEFA window to make an unresolved-match blocker disappear.

1. Inspect the worktree and preserve existing changes.

   ```powershell
   git status -sb
   ```

   Completion evidence: current branch, upstream, dirty paths, and latest
   harness handoff are known. Do not overwrite or revert existing changes.

2. Import verified results only. Future and still-live matches must remain
   pending. After settlement, calculate separate Low Risk, High Risk, and
   Parley record, P&L, ROI, bank, and pending counts. Analyze performance by
   market, selection and line, odds and predicted-probability bucket, quality,
   league, and material context layers. State whether the evidence supports a
   rule change or retaining the current rules; do not force a change from a
   small sample.

   Include `python scripts/paper_comparison.py pending` in the exact fixture
   scope for external final-score verification. Import verified paper-only
   match scores as well as official pick results; an elapsed result window
   alone does not prove a match is final. See `docs/PAPER_COMPARISON.md`.

   ```powershell
   python scripts\import_match_results.py match_results.csv
   ```

   Before the command, verify each newly added score against a current external
   source and match its teams, competition, kickoff, and fixture ID. After the
   command, reconcile imported, skipped, and future-skipped counts with the
   expected eligible rows. Zero imports is valid when nothing is eligible.

3. Study the saved friend cards as aggregate structure evidence, never as picks
   to copy.

   ```powershell
   python scripts\study_external_card.py friend_cards
   ```

4. Refresh completed domestic history before fitting. The dry run and live run
   must cover the configured historical seasons, the current season, all five
   production leagues, and their feeder divisions. The live write is allowed
   only after every source scope returns valid completed rows.

   ```powershell
   python scripts\update_historical.py --dry-run
   python scripts\update_historical.py
   ```

   Confirm every upcoming team has sufficient completed-match depth for the
   rolling evidence layers. Promoted-club feeder history is valid rolling
   evidence, but model fitting must still filter the likelihood data by exact
   production league.

5. Fetch the coming seven-day fixtures for all five leagues.

   ```powershell
   python scripts\fetch_weekly_fixtures.py --from-date $UpcomingFrom --to-date $UpcomingTo
   ```

   The collector uses one ESPN request per day because the mirror may reject a
   multi-day scoreboard range. Confirm that every saved fixture is unique,
   scheduled, in-window, and assigned to one of the five configured leagues.
   Review the stale count before continuing.

6. Apply the European observation gate. For every coming-fixture team that
   played in the relevant midweek UEFA round, confirm the match is final and
   review its result and player/team effects listed above. Do not continue if
   any relevant match is unresolved.

   ```powershell
   python scripts\import_uefa_context.py --from-date $UefaFrom --to-date $UefaTo --upcoming-from $UpcomingFrom --upcoming-to $UpcomingTo --dry-run
   python scripts\import_uefa_context.py --from-date $UefaFrom --to-date $UefaTo --upcoming-from $UpcomingFrom --upcoming-to $UpcomingTo
   ```

   Run the live command only when the dry run reports zero unresolved relevant
   matches. Record every completed relevant match and its affected domestic
   team. The live step stores only completed relevant UEFA matches, writes the
   current weekly observation artifact, and refreshes European-schedule
   coverage for the coming domestic teams. It does not certify rotation,
   manager or international workload and preserves those independent reviews.

7. Refresh post-transfer-window squads and positional depth. The dry run must
   validate all clubs before the live snapshot is replaced.

   ```powershell
   python scripts\fetch_squad_depth.py --dry-run
   python scripts\fetch_squad_depth.py
   ```

   The dry run must validate all configured clubs and minimum roster sizes.
   Any missing or undersized roster blocks the live replacement.

8. Refresh team news fail-closed. Never append a second copy of the same injury
   feed.

   ```powershell
   python scrapers\browser_news_scraper.py --dry-run
   python scrapers\browser_news_scraper.py
   ```

   Review source coverage, team coverage, duplicate counts, confidence, and
   fallback use. A successful zero-injury check must persist a
   `team_news_coverage` row; otherwise zero injury rows remain a coverage gap.

9. Fit the model and save the 14-layer context audit.

   First refresh current standings using the explicit season identity of each
   saved ESPN fixture. Review the dry-run counts before publishing the exact
   snapshot. This writes `data/league_standings.json`, not the database/card:

   ```powershell
   python scripts\fetch_league_standings.py --from-date $UpcomingFrom --to-date $UpcomingTo --dry-run --report output\standings-review.json
   python scripts\fetch_league_standings.py --from-date $UpcomingFrom --to-date $UpcomingTo --from-report output\standings-review.json
   ```

   Both lambda motivation and selection standings use this source-season
   snapshot. Missing, wrong-fixture, stale (>6h), or after-kickoff snapshots
   cannot fall back to a cumulative or 365-day league table.

   Before fitting, collect sourced, dated, fixture-specific manager and rotation
   reviews across the supported scoped forecast pool, including forecasts whose
   current prices do not yet pass selection. For long club gaps,
   review international minutes/travel/return status. Follow
   `docs/CONTEXT_REVIEW_FORMAT.md`, validate the exact scope, then import:

   ```powershell
   python scripts\import_context_reviews.py output\context-reviews.json --from-date $UpcomingFrom --to-date $UpcomingTo --dry-run
   python scripts\import_context_reviews.py output\context-reviews.json --from-date $UpcomingFrom --to-date $UpcomingTo
   ```

   A missing review excludes affected candidates; it does not authorize a
   fabricated zero-signal entry or removal of unrelated eligible fixtures.

   ```powershell
   python main.py --skip-scrape --no-fatigue --predictions-only
   ```

   Confirm each league was fitted only from completed rows with that exact
   league, prediction generation is limited to the configured future horizon,
   each eligible fixture has a `FITTED` forecast with the matching model league
   and at least eight real exact-league training matches per fixture team in
   the capped fit sample, timestamps are current, and all 14
   adjustment layers were saved. Review reported exclusions: fitting retries
   once with broader exact-league history before skipping affected fixtures;
   valid fixtures in other leagues can continue. Existing UEFA/context gates
   still apply. `--no-fatigue` avoids
   the legacy separate fatigue pass; the approved adjustment stack still owns
   European, cup, rest, and rotation evidence.

   Forecasts now persist separate home/away training counts. A 200-match league
   total is insufficient proof of club coverage. Unknown legacy counts require
   recomputation; existing pending picks remain intact. New manager/rotation
   evidence is required by the context gate. A long club break does not itself
   prove player rest. Before staking, refresh executable prices and official
   lineups/international-return news; this planning-stage review cannot certify
   a future final lineup.

10. Fetch Polymarket odds safely. Continue to the live import only when the dry
   run has acceptable unresolved coverage, zero fake fixture creation, and no
   invalid market row survives the converter. The reported `rejected_rows`
   count may be non-zero: it records missing, excessively wide, or incoherent
   books that were excluded before import. Review and report those rejections;
   do not treat their safe exclusion as contamination of the retained rows.

   ```powershell
   python scripts\scrape_polymarket_full.py --days 7 --dry-run
   python scripts\scrape_polymarket_full.py --days 7
   ```

   Never use `--create-missing` unless Rollo explicitly requests it.
   The dry run must show no fake fixture creation and no accepted missing,
   excessively wide, or logically incoherent books. Stop if a rejected market
   remains in the import set or its rejection cannot be explained. Official
   odds use the executable ask, never an `outcomePrices` midpoint.

11. Create a draft and inspect its singles, new Parley slips, blockers, and
   overlap exclusions before publishing. Preview does not write the database
   or dashboard. If the draft contains filler, weak probabilities,
   `SKIP` quality, missing evidence, repeated loss traps, or football-context
   contradictions, identify the cause. Correct and rebuild when that work is
   authorized; otherwise report the exact blocker. Do not loosen gates or tune
   parameters merely to produce picks.

   ```powershell
   python scripts\rebuild_card.py --preview output\card-review.json
   ```

   Codex audits the draft against the final-card rules below. Publish only the
   exact reviewed artifact with zero blockers. If inputs change, repeat the
   preview and review; do not edit the JSON to bypass a blocker.

   ```powershell
   python scripts\rebuild_card.py --publish-reviewed output\card-review.json
   ```

   Publication requires exact-market odds and predictions no older than 6
   hours. Every existing pending pick remains active and visible until normal
   settlement. A refresh only adds picks on unused matches, up to the band's
   total card ceiling. Existing Parley slips remain intact. New singles avoid
   pending single and Parley matches, and new slips avoid all pending exposure,
   proposed singles, and each other. A pending Conservative or Balanced slip
   blocks another slip with the same label. Do not present
   retained older pending records as freshly reviewed recommendations.
   Immediately before publication, refresh the executable price of every
   proposed selection and compare it with the preview. Material movement,
   stale or absent books, or a newly wide spread requires new odds, a new
   preview, and another review.

12. Review model evidence for the final pending picks.

    ```powershell
    python scripts\adjustment_layer_report.py
    python scripts\news_impact_report.py
    ```

13. Validate before delivery.

    ```powershell
    $env:PYTHONDONTWRITEBYTECODE='1'
    python -m unittest discover -s tests -p 'test_*.py'
    python -m py_compile main.py models\core.py analysis\adjustment_layers.py analysis\edge_calculator.py dashboard\generator.py scrapers\browser_news_scraper.py scrapers\football_data.py scripts\adjustment_layer_report.py scripts\fetch_weekly_fixtures.py scripts\fetch_squad_depth.py scripts\import_uefa_context.py scripts\rebuild_card.py scripts\import_match_results.py scripts\study_external_card.py scripts\scrape_polymarket_full.py scripts\import_historical_odds.py scripts\update_historical.py utils\match_resolver.py utils\odds_quality.py utils\team_normalizer.py
    git diff --check
    ```

    Also run SQLite `PRAGMA quick_check` against `data\rollo_stake.db`. Serve
    `dashboard\index.html` with
    `python -m http.server 8000 --directory dashboard`, verify desktop and
    mobile rendering, and stop the temporary server. The dashboard's
    uncovered-fixture table uses 10 rows per page with visible page controls
    when uncovered fixtures exist.

14. Record the handoff as the final repository action.

    ```powershell
    python -m rollo_harness.cli handoff --agent codex-sol --summary "<verified outcome>" --next "<next action>"
    ```

    Use `--status blocked` when an external gate prevents continuation. State
    which stages completed, which stages did not run, validation evidence, and
    whether anything was committed or pushed.

## Final Card Audit

Every newly generated official single must pass all of these checks. Preserve
older pending picks whose matches have already started so they can settle;
do not delete them to make the new-card audit pass.

- Kickoff is still in the future and inside the requested window.
- The match exists in the fetched fixture slate.
- Polymarket odds are fresh and resolved to that exact existing match.
- Market is one of `1X2`, `OU`, `BTTS`, `TT`, or supported `AH`.
- The forecast has successful exact-league fit provenance and both teams have fitted parameters.
- No quarter line in AH, OU, or TT is used.
- Only one official pick is selected per match.
- The risk band can afford its flat stake.
- Low Risk has model probability at least 55%, edge at least 10%, and quality
  `KEEP` or better.
- Required context layers have usable evidence. Goal markets require rolling
  form, Elo/strength of schedule, finishing evidence, injuries, and rest days.
- Learned hard-loss traps do not match.
- A goal pick with multiple stronger contradictory context signals is rejected.
- Team-total and match-total markets are never confused.

## Improvement Contract

Reviewed publication automatically attempts the conservative probability paper
comparison. Follow [PAPER_COMPARISON.md](docs/PAPER_COMPARISON.md) for snapshot
evidence, optional reviewed book JSON, research failure warnings, automatic
post-import reports and explicit cost scenarios. Report whether capture
succeeded; zero captures means the prospective trial has not started. Include
available weekly coverage and comparison results in the learning review. Four
completed publication weeks request review and never authorize promotion.

Improvement is not "the model changed" and is not "more picks." Each weekly
cycle must show:

1. The previous card's settled record, P&L, ROI, and losing shapes.
2. Calibration and performance splits by market, selection/line, odds and
   probability bucket, quality, league, and material context where the sample
   supports a conclusion.
3. The evidence-supported learning or selection change, or the reason no change
   is justified. A weekly run does not require parameter or code changes.
4. Which relevant midweek European matches were reviewed and how their lineups,
   minutes, injuries, discipline, rotation, extra time, travel, and rest affect
   the coming fixtures.
5. The new card's pick count and quality distribution.
6. The safeguards that removed candidates from the card.
7. After settlement, whether hit rate, P&L, and ROI actually improved.

Process improvement may be reported immediately. Performance improvement is
only proven after the matches settle.

## Historical Reference Snapshot

This is a dated reference from the run completed on September 3, 2026. It must
be refreshed rather than reused as current truth.

- Latest settled weekly comparison baseline: 6W-5L.
- Low Risk all-time: 29W-20L-1P, +$103.741, +20.7% ROI, $203.741 bank.
- High Risk all-time: 4W-21L, -$96, -38.4% ROI, $4 bank; paused below stake.
- Parley all-time: 0W-4L, -$20, -100% ROI, $80 bank.
- The updated September 3 card contained ten Low Risk `KEEP` singles and no High Risk
  picks.
- The clean refresh covered 49 fixtures, 1,813 supported Polymarket odds rows,
  96 club squads with 2,842 players, and 355 deduplicated team-news rows.
- The run passed 21 tests, compilation, database integrity checks, automated
  card auditing, and desktop/mobile dashboard QA.

The next agent must query the live database and current sources before quoting
any of these numbers.
