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


def find_incoherent_selections(rows: list[dict]) -> set[tuple[str, str]]:
    """Identify prices that violate basic football-market relationships."""
    probabilities = {}
    for row in rows:
        try:
            odds = float(row.get("odds") or 0)
        except (TypeError, ValueError):
            continue
        if odds > 1:
            probabilities[(str(row.get("market") or ""), str(row.get("selection") or ""))] = 1.0 / odds

    bad = set()
    btts_yes = probabilities.get(("BTTS", "BTTS Yes"))
    if btts_yes is not None:
        for (market, selection), team_scores in probabilities.items():
            if market != "TT" or not selection.endswith(" O0.5"):
                continue
            if btts_yes > team_scores + COHERENCE_TOLERANCE:
                bad.add((market, selection))
                bad.add((market, selection[:-5] + " U0.5"))

    for market, pattern in (("TT", r"^(.+?) O(\d+(?:\.\d+)?)$"), ("OU", r"^Over (\d+(?:\.\d+)?)$")):
        groups = defaultdict(list)
        for (row_market, selection), probability in probabilities.items():
            if row_market != market:
                continue
            match = re.match(pattern, selection)
            if not match:
                continue
            if market == "TT":
                group, line = match.group(1), float(match.group(2))
            else:
                group, line = "match", float(match.group(1))
            groups[group].append((line, probability, selection))

        for items in groups.values():
            items.sort()
            for lower, higher in zip(items, items[1:]):
                if lower[1] + COHERENCE_TOLERANCE >= higher[1]:
                    continue
                for line, _prob, selection in (lower, higher):
                    bad.add((market, selection))
                    if market == "TT":
                        bad.add((market, re.sub(r" O(?=\d)", " U", selection, count=1)))
                    else:
                        bad.add((market, f"Under {line:g}"))

    return bad
