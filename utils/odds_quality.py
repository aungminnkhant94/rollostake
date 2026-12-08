"""Fail-closed quality checks for imported market prices."""

import math
import re
from collections import defaultdict


MAX_TOP_OF_BOOK_SPREAD = 0.10
COHERENCE_TOLERANCE = 0.02


def _probability(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if 0 < value < 1 else None


def executable_binary_prices(market: dict):
    """Return executable buy prices for the first and second binary outcomes.

    Polymarket's ``outcomePrices`` can be a midpoint rather than a fillable
    quote. The first outcome is bought at the first token's best ask. Buying
    the complementary second outcome is equivalent to ``1 - best bid``.
    Markets without a complete, reasonably tight top of book are rejected.
    """
    best_bid = _probability(market.get("bestBid"))
    best_ask = _probability(market.get("bestAsk"))
    if best_bid is None or best_ask is None:
        return None
    spread = best_ask - best_bid
    if spread < 0 or (
        spread > MAX_TOP_OF_BOOK_SPREAD
        and not math.isclose(spread, MAX_TOP_OF_BOOK_SPREAD, rel_tol=0, abs_tol=1e-12)
    ):
        return None
    second_ask = 1.0 - best_bid
    if not 0 < second_ask < 1:
        return None
    return best_ask, second_ask


def _pair_variants(market: str, selection: str, line_text: str, line: float) -> set[tuple[str, str]]:
    """Return selection and its opposite-side label preserving exact decimal text."""
    labels = {(market, selection)}
    if market == "TT":
        if re.search(r" O\d+(?:\.\d+)?$", selection):
            labels.add((market, re.sub(r" O(?=\d+(?:\.\d+)?$)", " U", selection)))
        elif re.search(r" U\d+(?:\.\d+)?$", selection):
            labels.add((market, re.sub(r" U(?=\d+(?:\.\d+)?$)", " O", selection)))
    elif market == "OU":
        opposite = "Under" if selection.startswith("Over ") else "Over"
        labels.add((market, f"{opposite} {line_text}"))
        labels.add((market, f"{opposite} {line:g}"))
    return labels


def find_incoherent_selections(rows: list[dict]) -> set[tuple[str, str]]:
    """Identify prices that violate basic football-market dominance axioms."""
    probabilities = {}
    for row in rows:
        try:
            odds = float(row.get("odds") or 0)
        except (TypeError, ValueError):
            continue
        if odds > 1 and math.isfinite(odds):
            probabilities[(str(row.get("market") or ""), str(row.get("selection") or ""))] = 1.0 / odds

    bad = set()
    btts_yes = probabilities.get(("BTTS", "BTTS Yes"))
    if btts_yes is not None:
        # {H >= 1, A >= 1} subset {team >= 1}
        for (market, selection), team_scores in probabilities.items():
            if market != "TT" or not selection.endswith(" O0.5"):
                continue
            if btts_yes > team_scores + COHERENCE_TOLERANCE:
                bad.add((market, selection))
                bad.add((market, selection[:-5] + " U0.5"))
        # {H >= 1, A >= 1} subset {H + A >= 2}
        for (market, selection), over_prob in probabilities.items():
            if market != "OU":
                continue
            m = re.match(r"^Over (\d+(?:\.\d+)?)$", selection)
            if m and float(m.group(1)) <= 1.5 and btts_yes > over_prob + COHERENCE_TOLERANCE:
                bad.add(("BTTS", "BTTS Yes"))
                bad.add(("BTTS", "BTTS No"))
                bad.update(_pair_variants("OU", selection, m.group(1), float(m.group(1))))

    # Full-pair monotonicity across lines (catches staircase transitivity leaks)
    mono_specs = (
        ("TT", r"^(.+?) O(\d+(?:\.\d+)?)$", False),   # higher line -> lower prob
        ("TT", r"^(.+?) U(\d+(?:\.\d+)?)$", True),    # higher line -> higher prob
        ("OU", r"^Over (\d+(?:\.\d+)?)$", False),     # higher line -> lower prob
        ("OU", r"^Under (\d+(?:\.\d+)?)$", True),     # higher line -> higher prob
        ("AH", r"^(.+?)\s+AH\s+([+-]?\d+(?:\.\d+)?)$", True),  # larger handicap -> higher prob
    )
    ou_overs = []
    for market, pattern, increasing in mono_specs:
        groups = defaultdict(list)
        for (row_market, selection), probability in probabilities.items():
            if row_market != market:
                continue
            match = re.match(pattern, selection)
            if not match:
                continue
            if market == "OU":
                group, line_text = "match", match.group(1)
            else:
                group, line_text = match.group(1), match.group(2)
            line = float(line_text)
            groups[group].append((line, probability, selection, line_text))
            if market == "OU" and not increasing:
                ou_overs.append((line, probability, selection, line_text))

        for items in groups.values():
            items.sort(key=lambda item: item[0])
            for i in range(len(items)):
                low = items[i]
                for j in range(i + 1, len(items)):
                    high = items[j]
                    if low[0] == high[0]:
                        continue
                    violated = (
                        low[1] > high[1] + COHERENCE_TOLERANCE
                        if increasing
                        else high[1] > low[1] + COHERENCE_TOLERANCE
                    )
                    if violated:
                        for line, _prob, sel, line_text in (low, high):
                            bad.update(_pair_variants(market, sel, line_text, line))

    # {team >= k} subset {H + A >= k}
    if ou_overs:
        for (row_market, selection), tt_prob in probabilities.items():
            if row_market != "TT":
                continue
            match = re.match(r"^(.+?) O(\d+(?:\.\d+)?)$", selection)
            if not match:
                continue
            tt_line_text = match.group(2)
            tt_line = float(tt_line_text)
            for ou_line, ou_prob, ou_sel, ou_text in ou_overs:
                if ou_line <= tt_line and tt_prob > ou_prob + COHERENCE_TOLERANCE:
                    bad.update(_pair_variants("TT", selection, tt_line_text, tt_line))
                    bad.update(_pair_variants("OU", ou_sel, ou_text, ou_line))

    return bad
