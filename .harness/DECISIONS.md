# Decisions

## 2026-10-17 — Current-season standings and weekly Low Risk count

- Rollo clarified the weekly target as 8-10 Low Risk singles. Parley slips
  and legs are counted separately. Preserve the ceiling of ten and all
  probability, edge, training, context, bank and publication gates. Complete
  the scoped input review before explaining any remaining shortfall.
- Supersede the all-history motivation table and 365-day selection table.
  Both now read the same sourced standings snapshot, tied to each fixture's
  explicit ESPN season, competition, teams and kickoff. Missing, mismatched,
  future-dated, after-kickoff or over-six-hour-old evidence supplies no numeric
  table adjustment. Never fall back to rankings accumulated across seasons.
- Collect and dry-run review `scripts/fetch_league_standings.py` before the
  weekly fit. Preview fingerprints include the reader and snapshot, so an
  input change invalidates approval. Early-season tables with fewer than six
  games are reviewed NO_SIGNAL rather than fabricated motivation.
- Regression cases reproduced the wrong historical bonus before the repair;
  102 tests pass with the new reader and publication fingerprint coverage.
  This establishes corrected input handling, not improved future hit rate.

## 2026-10-02 — Recover first, then exclude unsupported forecasts

- Improvement #1 is authorized: retry failed/insufficient league fits once
  using broader real exact-league history and a larger iteration budget.
  Covered fixtures remain eligible even when another fixture or league fails.
- New official singles and Parley legs require persisted successful fit
  eligibility; demo/default/unseen-team forecasts and unsupported quarter
  lines in AH, OU, and TT are excluded before ranking and rechecked at save.
- Legacy forecasts need recomputation before new publication. Pending picks,
  settled history, and the existing UEFA/context/price/bank/review gates remain
  in force. This implementation did not run a weekly card or write live data.

## 2026-10-02 — GPT-6.1 Sol for RolloStake

- Rollo selected GPT-6.1 Sol for future Codex work on this project. This
  supersedes the September 23 GPT-6 Sol model preference; retain High reasoning
  because this request changes only the model.
- Keep `codex-sol` as the stable harness identity. This guidance records the
  preference and does not change or verify the active app model.

## 2026-09-23 — GPT-6 Sol High for RolloStake

- Rollo selected GPT-6 Sol with High reasoning for future Codex work on this
  project. This supersedes only the September 5 Astra High model preference.
- Keep `codex-sol` as the stable harness identity; it does not verify or set
  the active app model. The existing Codex/Kimi work division and scope gates
  remain in force.

## 2026-09-08 — Separate weekly learning and European observation gate

- The completed-card review is a separate stage: verify and settle eligible
  results, report Low Risk, High Risk, and Parley separately, analyze meaningful
  performance and calibration segments, and record an evidence-backed
  keep/change decision. It does not generate coming-week picks.
- Before a requested coming-week card is fitted or priced, identify teams in
  the coming domestic fixture pool that played in the intervening Champions
  League, Europa League, or Conference League round. Wait until every relevant
  match is final.
- Review scores, lineups, substitutions and minutes, injuries, suspensions and
  red cards, rotation, extra time, travel, rest, and material performance
  evidence. Refresh affected context inputs before model fitting.
- A live, postponed, abandoned, or unresolved relevant European match blocks
  fitting, odds import, card preview, and publication. Unrelated UEFA matches do
  not need review for the card.

## 2026-09-05 — Authorized card remediation and review gate

Rollo approved implementation after the read-only card audit. This supersedes
the earlier instruction-only restriction for the scoped remediation: correct
BTTS probability, reconcile injury identities and missing recent history,
refresh evidence, recalculate, and audit before publication. Kimi collects and
computes within bounded assignments; Codex owns evidence review and publication.
Neither model independently invents picks outside the implemented algorithm.

`main.py` now defaults to predictions only. `rebuild_card.py --preview PATH`
writes a draft without touching the card; `--publish-reviewed PATH` checks exact
inputs/selections and freshness before saving. Replaced future recommendations
remain as `superseded`; settlement excludes them. Started/undated pending picks
and existing Parley slips remain intact. New Parley slips do not share matches
with existing exposure or new singles/slips. Retained older pending picks are
historical obligations, not a fresh endorsement.

Record durable project/architectural decisions here. Do not use this file as a chat transcript.

## 2026-10-13 — Authorized postmortem repairs and evidence boundaries

- Rollo authorized implementing the postmortem recommendations. Correct injury
  roles and misleading goal-market H2H reasoning; preserve flat stakes, ledger,
  pending obligations and the reviewed-publication gate.
- Superseding total-league-only coverage as sufficient selection evidence:
  official forecasts must persist at least eight capped exact-league matches
  per team. This is an evidence floor, not a performance-tuned threshold or
  proof of calibration. Missing legacy counts require recomputation before new
  use; existing picks are never rewritten.
- Superseding key-presence/schedule-only context certification: manager and
  rotation require sourced, dated fixture-specific reviews. UEFA writes its
  own coverage only. Long club gaps require resolved player workload before
  full-rest assumptions. The importer validates exact scope before merging.
- Recovered after-kickoff ledger entries remain in accounting but cannot train
  forecast ranking, loss traps or reliability. Independent Parley leg evidence
  may strengthen downside calibration; do not double-count the singles penalty.
- Decay/shrinkage remain isolated research. Chronological historical comparison
  is permitted; missing historic context/executable prices prevent production
  or profitability claims. No parameter promotion from this week's losses.

## 2026-09-04 — Rollo is never the inter-agent relay

- Rollo initiates a weekly run once; he is not responsible for copying prompts,
  command output, approvals, or status between Codex and Kimi K3.
- Codex decomposes the run and adds bounded Kimi work through
  `rollo_harness.cli task add`.
- Kimi K3 discovers ready work through `rollo_harness.cli context` or
  `rollo_harness.cli task list`, then records `task start`, `task done`, and a
  final `handoff` with evidence and next action.
- Codex reads Kimi's task results and handoff directly from `.harness`, performs
  the quality gate, and adds the next task without involving Rollo.
- Long-running mechanical stages belong to Kimi; reasoning, learning changes,
  official-card approval, and final reporting belong to Codex.
- Neither agent may ask Rollo to relay information that is available in the
  harness, working tree, logs, database, or Git history.

## 2026-09-05 — Astra High and instruction scope

- Rollo selected GPT-6 Astra with High reasoning for Codex work on RolloStake.
  Keep `codex-sol` as the existing harness identity; it is not the model setting.
- The model change does not replace the September 4 Codex/Kimi coordination
  agreement. Apply that agreement to authorized weekly work, not every review
  or instruction edit, and serialize writers to the live database and card.
- `AGENTS.md` selects the task scope; `WEEKLY_AGENT_HANDOFF.md` owns the full
  weekly sequence; the `stake` skill routes to those documents. Explicit user
  restrictions override workflow defaults.
- The September 5 instruction audit authorizes guidance and handoff changes
  only. It does not authorize code, settings, betting-data, or dashboard changes.
- Corrected the documented rebuild behavior: future pending picks can be
  replaced, settled and known already-started picks are preserved, and unknown
  kickoffs remain a documented implementation gap. No implementation was changed.

## 2026-10-22 — Prospective conservative probability comparison

- Rollo authorized implementation of the current / fixed half model-price /
  damped rolling-form paper comparison. Existing official probabilities,
  stakes, selection rules and pending obligations remain production inputs.
- Capture at reviewed publication, in a frozen private runtime, using the
  existing selectors. Archive hashes and a successful-publication receipt.
  Optional capture failures warn/log; recheck live inputs and gates before
  publishing. Missing evidence excludes affected damped fixtures.
- Result reviews include the paper pending-fixture query and import only
  independently verified finals, including paper-only matches. Reports pair
  frozen forecasts, deduplicate exposure, separate risk bands/Parley and show
  explicit coverage and missing costs. Four completed publication weeks mean
  review, not promotion. Common production history, exposure and bank per
  batch are controlled; this is not autonomous alternate-history replay.
- `docs/PAPER_COMPARISON.md` is the operational reference. Snapshot data stay
  local/ignored. No next-week workflow, refit, new picks, Git commit or push was
  part of this implementation. Full validation: 121 tests, compilation,
  skill/diff checks, and unchanged live data/settings/dashboard hashes.
