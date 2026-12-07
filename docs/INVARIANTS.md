# RolloStake invariant audit · December 4, 2026

This audit covers the result importer, single-pick affordability, settlement
arithmetic, and the frozen paper worker. The test suite exercises the claims
below on private SQLite databases. The proofs state their assumptions
explicitly. Whole-program behavior, concurrent writers, and live market
behavior need separate evidence.

## Profitability target

Measure 10× as estimated **net Low Risk dollars** over the same prospectively
captured weeks, with the same reference stake and weekly cap. Compare fees,
entry costs, exposure, and the worst week alongside net dollars. Count
Parley separately because synthetic slip prices do not establish combo
execution costs. [Polymarket fees](https://docs.polymarket.com/trading/fees)

With constant decimal payout per share and binary settlement, expected
profit per share is the forecast win probability minus all-in cost per
share. Positive expectation still permits a loss whenever the contract
loses. For the paper market anchor, `q = (p + 1/o)/2` yields
`q·o − 1 = (p·o − 1)/2` for every probability `p` and decimal price
`o > 1`. The transformation halves signed gross edge. Thresholds can
therefore change which picks qualify. Realized profit must be measured on
future settled picks.

## Settlement and capital invariants

| Invariant | Proof or evidence | Coverage |
|---|---|---|
| Equivalent kickoff representations admit settlement at the same time. | Aware timestamps and Macau-local timestamps are converted to the same UTC instant. Both score entry points now evaluate the same inequality, `now ≥ kickoff + 105 minutes`. Source confirmation of a final result is separate. | Generated cases straddle the boundary by one microsecond in three representations. Both score entry points reject unfinished fixtures. |
| A score can propagate only to exact aliases. | The alias query matches ordered team names and competition. The second filter requires a non-null equal UTC kickoff instant. Therefore a different competition or instant cannot enter the alias update set. | Reproduced the previous three-day rule updating another fixture. Tested exact aliases in UTC and Macau formats with unrelated fixtures at offsets from 0 to 72 hours. |
| A known ID cannot override conflicting supplied identity fields. | In strict mode each supplied team, league and kickoff is a necessary condition for returning the ID. A missing ID in the database returns an empty match directly. | Generated individual mutations to the ID, teams, kickoff and competition. A local CSV snapshot was checked for team compatibility where the fixture ID existed. |
| New single stakes fit available capital under a fixed ledger snapshot. | For positive flat stake `s`, settled bank `B`, and existing pending stakes `R`, the count is capped by `max(0, floor((B−R)/s))`. If `B≥R`, multiplying the floor inequality by `s` bounds new exposure by `B−R`. If `B<R`, zero slots means zero new stakes. Other selection gates only reduce the count. | Generated 30 profit and reserve combinations including null legacy Low Risk codes, a void row and a separate High Risk reserve. The proof assumes valid currency inputs and a stable snapshot. |
| Paired markets complement each other on supported lines. | Complementary outcomes evaluate `x` and `−x`, so positive and negative margins exchange wins and losses. Equal margins push on both sides. Integer score sums and margins cannot equal a half-integer. BTTS Yes and No are boolean complements. | Enumerated scores 0–6, nine supported lines, three paired market families and both BTTS sides. |
| A Parley loss dominates any later outcome. | Once one leg loses, the conjunction is false. Without a loss, an unresolved leg leaves the conjunction undecided. Wins multiply their prices and pushes are multiplicative identities. The second settlement pass only updates pending rows. | Enumerated all 80 two-leg and three-leg states across pending, win, push and loss. Checked payout and second-pass idempotence. |
| Quarter lines remain unsupported regardless of a representable line's magnitude. | A finite representable value is an integer or half-integer exactly when its absolute fractional part is 0 or 0.5. This test requires neither a relative tolerance nor doubling the value. | Generated integer, half and quarter increments across magnitudes. The old relative tolerance accepted a quarter at `10¹² + 0.25` and doubling a finite `1e308` overflowed. |
| An executable binary book accepts a ten-cent spread at its inclusive cap. | For bid `b` and ask `a`, the two buys cost `a` and `1−b`. Their combined price is `1+(a−b)`. The float comparison tolerates only rounding at the inclusive cap. | Generated 112 bid and spread cases. The old subtraction rejected four valid ten-cent spreads, including 45¢/55¢. |
| The Low Risk Under 2.5 count survives refreshes and Macau week boundaries. | The counted set is the union of outstanding qualifying picks and qualifying settled picks placed within the current Macau week through the review instant. The status classes are disjoint. | Generated 180 combinations of time, market, line, band and status alongside the existing draft test. |

Run the generated checks with `python -m unittest discover -s tests -p 'test_ledger_properties.py'`.

## Frozen calculation

The private paper worker resolves the fixture timezone once for its immutable
settings and reads single-pick capital once per band per strategy when
building its diagnostic rows. Scope restoration is tested even when an
operation raises. The normal resolver continues to read current settings.

On the same post-publication SQLite snapshot, the old worker completed in
160.93 seconds and the revised worker in 42.19 seconds. All three variants
returned READY and their 19,575 forecast rows and full JSON outputs were
byte-for-byte identical. A second run of the final code finished in 40.99
seconds with the same output. This was a private performance benchmark. It has no
official publication receipt and contributes zero additional prospective
weeks. This measurement leaves ample room inside the 180-second worker
budget on that snapshot. Other slates may take longer.

## Open counterexamples and proof limits

- **Team-name overlap.** With home `Home`, away `Home City`, and final
  score 2–0, `_settle_selection("Home City Win", "1X2", "Home", "Home City", 2, 0)`
  returns a win. The substring can select the wrong team. Canonical market
  labels and known aliases need identity tests shared by pricing and settlement.
- **Legacy pick override.** With a future scheduled fixture and a pending
  pick at decimal odds 2, `main.settle_pick(id, "win")` records a win
  while the match stays scheduled. The guarded match-score paths now share
  the time check. This separate manual override remains a bypass.
- **Writer interleavings.** The single-process capital proof holds for a
  fixed snapshot. Preview fingerprint checks and separate single and Parley
  writes do not constitute a proof of atomic publication under concurrent
  writers or process loss.
- **Source identity without a supplied ID.** The legacy team-only fallback
  can be ambiguous when the same ordered teams have multiple fixtures.
  Strict metadata checks on explicit result IDs do not prove the ID-free path.

## Historical coverage

The reachable Git history includes resolver repair (`39d8fab`), settlement
and ledger repairs (`80e0bd5`, `b90b2fe`, `3c50eca`, `688282b`),
bank pausing (`69ffd30`), Parley persistence (`1091612`), market and
context hardening (`8257202`, `acf4bc6`, `cc199a1`), and frozen-paper
and standings work (`9521059`). The generated suite revisits the identity,
time, bank, paired-market and Parley families. Keep the existing example
regressions for current-season standings, injury roles, forecast provenance,
odds discovery, squad depth, and exposure caps. Those families have only
partial generated coverage. Historical re-imports, visual repairs, provider
fallbacks and the independent research agent's patch parser still require
case-by-case reconstruction.

The cleanup removed a duplicate match-score implementation plus unused
dashboard and friend-card helpers. Existing Python files went from 22,357
to 22,117 lines, counting tests. The generated property tests added 231
lines in a new file. The friend-card CLI generated equal profiles for all four
inputs before and after the cleanup, apart from the creation timestamp.

## Additional contracts identified

| Contract | Current evidence |
|---|---|
| Fitted forecasts use the fixture's league and have support for both teams. | Forecast provenance and team-specific support have existing example tests. Exact training source exclusion and point-in-time correctness across every source are unproved. |
| Context evidence is sourced for the exact fixture and predates kickoff. | Context review and current-season standings suites include stale, future, mismatched and missing data examples. These checks do not establish that the source's claim is true. |
| Official publication uses the same inputs and selections the reviewer approved. | The production path compares the saved and rebuilt drafts and repeats freshness and fingerprint checks after optional capture. The latest fingerprint also includes the settings loader, kickoff resolver and team alias map. Concurrent database changes and complete dependency coverage are unproved. |
| Existing pending exposure stays in the ledger and occupies the card's capacity. | Review and Parley tests cover existing picks and slips as examples. Cross-caller and concurrent publication still need generated state-machine coverage. |
| Paper reports admit only verified captures and preserve the official ledger. | Manifest and private-worker tests exercise capture and publication. The performance benchmark changed no live bytes. Long-term cost receipt completeness and live profitability remain observational. |
| Dashboard result buttons are previews and history stays separate by risk band. | The page uses browser storage for previews. Visual rendering, date ordering and database isolation have separate checks. The dashboard is outside the algebraic settlement proof. |
