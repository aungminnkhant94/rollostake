# Conservative probability paper comparison

The next normal reviewed publication automatically freezes three core versions
plus two isolated Model V2 challengers (`extra_variants`):

| Version | Group | Probability / edge change |
|---|---|---|
| `current` | core | Existing production probabilities, calibration and selection rules |
| `price_anchor_half` | core | Average the existing calibrated probability and `1 / executable decimal odds` |
| `rolling_form_damped` | core | Halve the rolling-form lambda movement, then rerun all later adjustment layers |
| `model_v2_xg` | `extra_variants` | Refit `ModelV2DixonColes` (180-day decay, ridge `2.0`, 50% shot-xG blend, `0.65` red-card weight, 380-match window) on frozen pre-capture history, then rerun all 14 context layers |
| `model_v2_anchored_fee` | `extra_variants` | `model_v2_xg` + 50/50 market anchor + silent Polymarket 5% sports taker-fee edge adjustment |

Archived captures from earlier weeks remain valid and contribute to the
four-week core checkpoint unchanged; Model V2 challengers accumulate separate
prospective evidence in `model_v2_challengers`. The report also emits a
diagnostic `low_risk_fee_ev_trial` showing Polymarket 5% sports fee net returns,
net-EV filtering, and `OU`-only / `KEEP`-only subsets on `current` and
`price_anchor_half` Low Risk decisions without altering official picks or stakes.

These are paper experiments. Official picks, stakes, banks and model settings
continue through the existing reviewed publication gate. The 8–10 supported
Low Risk singles target remains separate from Parleys. A challenger may
produce fewer qualifying picks; coverage is a test result, never a reason to
lower its gates or insert filler.

Captures made after the December 3 card concentration fix apply the same
Low Risk match-total Under 2.5 limit to all three versions. Archived captures
retain the selection rules frozen at their publication. For comparisons across
this change, report the different selection rules alongside card coverage.

## Normal weekly use

`scripts/rebuild_card.py --publish-reviewed ...` captures the paper experiment
before writing official picks. Preview mode stays read-only. The official
inputs and publication evidence are checked again after capture. Optional
`--paper-quote-evidence PATH` archives the already reviewed book/depth JSON.

Each local capture in `data/paper_comparison/<input fingerprint>/` contains a
SQLite backup, frozen Python sources, analytical settings without API keys,
context/standings/friend-profile files, reviewed draft, complete latest-quote
candidate ledger, rejection reasons and all three paper versions. Each input
and result is hashed. A separate receipt records successful official
publication. Unpublished captures and invalid hashes are excluded from review.

The three versions execute in an isolated child process against private DB
copies. They reuse the current range and Parley selectors, including price,
context, loss-trap, pending-exposure and bankroll checks. The frozen baseline
must reproduce the reviewed official selections. Damped forecasts additionally
require complete pre-kickoff layer records and reproduction of the original
forecast from the frozen context; failure excludes that fixture from the
challenger. No league refit or external fetch occurs during capture.

If optional research capture fails, the official workflow continues through
its original gates. A warning and local `failures.jsonl` record identify the
missing experiment. A capture failure is not evidence that a test ran.
Capture time is bounded and reserves time for official publication; an imminent
kickoff skips the optional experiment rather than waiting on research work.
The private worker can reuse a timezone resolved from its frozen settings and
read the current stake capacity once per band for its diagnostic rows. The
[invariant audit](INVARIANTS.md) records the output-equivalence benchmark.

## Results and review

After a successful normal result import, `scripts/import_match_results.py`
refreshes `data/paper_comparison/latest-report.json` when a paper store exists.
The evaluator reads only exact completed matches with matching teams/kickoffs
and elapsed Macau settlement windows. It never imports results or changes the
live DB. It uses the official selection settlement rules, including pushes
and immediate slip losses.

```powershell
python scripts/paper_comparison.py status
python scripts/paper_comparison.py pending --output output/paper-results-needed.json
python scripts/paper_comparison.py report --output output/paper-comparison.json
```

At each results review, include the paper `pending` query in the exact fixture
scope sent for external final-score verification. It includes paper-only and
unselected forecast fixtures, not just official pending bets. `result_window_elapsed`
means a source check is eligible, not that the match is final. Import only
externally verified finals through the normal scoped result CSV/importer;
that can update a paper-only match without creating any official bet. Future,
live and unresolved fixtures remain pending. Four-week evaluation cannot
finish until the relevant frozen forecast matches have verified outcomes.

The report separates Low Risk, High Risk and Parley. Forecast scores use the
intersection of valid frozen match/market/selection/band records available in
all three versions. First eligible forecasts win; later refreshes cannot
rewrite an earlier probability. Multiple markets from one match are correlated,
so forecast-row counts are not independent match counts.

Paper card accounting uses first exposure per fixture across refreshes;
overlapping later bets/slips are listed as exclusions. It reports records,
gross P&L/ROI, losing runs, drawdown, probability scores, calibration buckets,
weekly coverage and missing records. Four distinct completed publication weeks
request a review. Empty or unavailable versions do not complete a week. The
checkpoint never promotes a model automatically.

The report also tracks a paper-only **two-pick cap on Low Risk match Under
2.5** in `low_risk_under_25_trial`. It starts from the current variant's
frozen selections at the same recorded odds and leaves omitted stakes idle.
Earlier reviewed publications consume slots first within each Macau week.
For picks from the same publication, rank by recorded edge, then model
probability, then match ID. Team totals, other match-total lines, and Parleys
are outside this trial. The report shows both portfolios, cash left idle,
and completed weeks in which the cap actually removed a pick.

The rule was chosen after the December 4 card. Captures published from
December 8 Macau enter its prospective record. Earlier results are replay
evidence. The three live singles cap and the model promotion checkpoint
remain governed by their existing rules.

Each batch holds production learning history, pending commitments and banks
fixed for a controlled probability comparison. These are additions under that
common state, not autonomous alternate betting histories. Weekly coverage sums
the first paper exposures logged during that publication week. Existing
commitments made before the experiment began are not backfilled.

## Execution costs

Saved-price gross profit is not net profit. By default net fields are `null`;
missing fees/slippage are not assumed to be zero. Book JSON is supporting
evidence, not confirmation of fills or costs.

For an explicit cost scenario, take `decision_id` values from the report:

```json
{"basis":"estimated","costs":{"<decision_id>":0.25}}
```

```powershell
python scripts/paper_comparison.py report --costs output/paper-costs.json --output output/paper-comparison-costed.json
```

Amounts are cash costs per entire decision, including a whole slip when the
decision is Parley. The basis is `estimated` or `provided`; the evaluator does
not independently verify those figures. Every settled decision in a track
needs an explicit finite nonnegative amount before aggregate net P&L/ROI is
shown. Automatic reports use no cost assumption; rerun a cost scenario with
its file explicitly. Actual account fills remain separate evidence.

## Scope and recovery

- Old completed cards cannot start this prospective trial. Historical study
  remains screening evidence only.
- Optional `capture --reviewed PATH` freezes an exact current unblocked draft
  without publishing official picks. Only normal reviewed publication confirms
  its receipt; standalone capture alone does not count.
- `status` performs no writes. Report outputs must be JSON and cannot overwrite
  protected project inputs. The private `_worker` refuses the live checkout.
- Research snapshots are local ignored runtime data; preserve them for the
  four-week review. Check `capture_failures`, unavailable fixtures, missing
  costs and coverage before drawing a conclusion.
- Retain existing quality and staking rules until independent chronological
  evidence and an explicit reviewed change support promotion.
