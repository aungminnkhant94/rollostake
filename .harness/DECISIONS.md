# Decisions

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
