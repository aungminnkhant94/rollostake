"""Market pricing, de-vigging, Polymarket fee math, and probability anchoring."""

from __future__ import annotations

import math
from typing import Iterable, Optional, Tuple


DEFAULT_POLYMARKET_SPORTS_FEE_RATE = 0.05


def _validate_odds(odds: Iterable[float]) -> Optional[Tuple[float, ...]]:
    values = tuple(odds)
    if len(values) < 2:
        return None
    out = []
    for raw in values:
        if isinstance(raw, bool):
            return None
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(val) or val <= 1.0:
            return None
        out.append(val)
    return tuple(out)


def devig_multiplicative(odds: Iterable[float]) -> Optional[Tuple[float, ...]]:
    """Convert decimal odds to fair probabilities via proportional normalization."""
    valid = _validate_odds(odds)
    if valid is None:
        return None
    implied = [1.0 / o for o in valid]
    total = sum(implied)
    if not math.isfinite(total) or total <= 0:
        return None
    return tuple(p / total for p in implied)


def devig_power(odds: Iterable[float], tol: float = 1e-12, max_iter: int = 100) -> Optional[Tuple[float, ...]]:
    """Convert decimal odds to fair probabilities via the Power method.

    Solves sum((1 / o_i) ** k) = 1 for k > 0. Accounts for favourite-longshot
    bias better than simple multiplicative normalization. Falls back to
    multiplicative normalization if the book has zero or negative overround.
    """
    valid = _validate_odds(odds)
    if valid is None:
        return None
    implied = [1.0 / o for o in valid]
    overround = sum(implied)
    if not math.isfinite(overround) or overround <= 0:
        return None
    if overround <= 1.0 + 1e-12:
        return tuple(p / overround for p in implied)

    # f(k) = sum(p_i ** k) is strictly decreasing in k for p_i in (0, 1).
    # At k = 1, f(1) = overround > 1. Find upper bound hi where f(hi) <= 1.
    lo = 1.0
    hi = 2.0
    while sum(p ** hi for p in implied) > 1.0 and hi < 1e6:
        hi *= 2.0

    for _ in range(max_iter):
        mid = 0.5 * (lo + hi)
        val = sum(p ** mid for p in implied)
        if abs(val - 1.0) <= tol:
            lo = hi = mid
            break
        if val > 1.0:
            lo = mid
        else:
            hi = mid

    k = 0.5 * (lo + hi)
    raw = [p ** k for p in implied]
    total = sum(raw)
    return tuple(p / total for p in raw)


def polymarket_taker_fee_per_share(price: float, fee_rate: float = DEFAULT_POLYMARKET_SPORTS_FEE_RATE) -> float:
    """Polymarket documented sports taker fee per share: r * p * (1 - p)."""
    p = float(price)
    r = float(fee_rate)
    if not math.isfinite(p) or not 0.0 < p < 1.0:
        raise ValueError("Share price must lie strictly between 0 and 1")
    if not math.isfinite(r) or r < 0.0:
        raise ValueError("Fee rate must be finite and nonnegative")
    return r * p * (1.0 - p)


def all_in_breakeven_prob(
    decimal_odds: float,
    fee_rate: float = DEFAULT_POLYMARKET_SPORTS_FEE_RATE,
    slippage: float = 0.0,
) -> float:
    """Return break-even win probability after Polymarket taker fee and slippage."""
    o = float(decimal_odds)
    r = float(fee_rate)
    slip = float(slippage)
    if not math.isfinite(o) or o <= 1.0:
        raise ValueError("Decimal odds must be finite and > 1.0")
    if not math.isfinite(r) or r < 0.0:
        raise ValueError("Fee rate must be finite and nonnegative")
    if not math.isfinite(slip) or slip < 0.0:
        raise ValueError("Slippage must be finite and nonnegative")
    ask = (1.0 / o) + slip
    if not 0.0 < ask < 1.0:
        raise ValueError("Effective ask price must lie strictly between 0 and 1")
    return ask + polymarket_taker_fee_per_share(ask, fee_rate=r)


def net_ev_fraction(
    model_prob: float,
    decimal_odds: float,
    fee_rate: float = DEFAULT_POLYMARKET_SPORTS_FEE_RATE,
    slippage: float = 0.0,
) -> float:
    """Expected net profit per $1 staked after Polymarket taker fee and slippage."""
    p = float(model_prob)
    if not math.isfinite(p) or not 0.0 < p < 1.0:
        raise ValueError("Model probability must lie strictly between 0 and 1")
    breakeven = all_in_breakeven_prob(decimal_odds, fee_rate=fee_rate, slippage=slippage)
    return (p / breakeven) - 1.0


def _logit(p: float) -> float:
    clipped = min(max(p, 1e-9), 1.0 - 1e-9)
    return math.log(clipped / (1.0 - clipped))


def _sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def anchor_probability(
    model_prob: float,
    market_prob: float,
    model_weight: float = 0.5,
    mode: str = "linear",
) -> float:
    """Blend model probability with a market probability using linear or log-odds pooling."""
    p = float(model_prob)
    m = float(market_prob)
    w = float(model_weight)
    if not (math.isfinite(p) and 0.0 < p < 1.0 and math.isfinite(m) and 0.0 < m < 1.0):
        raise ValueError("Probabilities must be finite and strictly in (0, 1)")
    if not (math.isfinite(w) and 0.0 <= w <= 1.0):
        raise ValueError("model_weight must be in [0, 1]")
    if mode == "linear":
        return w * p + (1.0 - w) * m
    if mode == "log_odds":
        return _sigmoid(w * _logit(p) + (1.0 - w) * _logit(m))
    raise ValueError(f"Unsupported anchor mode: {mode}")


def binary_clv(entry_odds: float, closing_fair_prob: float) -> float:
    """Probability-point CLV: positive means entry beat the sharp closing line."""
    o = float(entry_odds)
    c = float(closing_fair_prob)
    if not math.isfinite(o) or o <= 1.0:
        raise ValueError("Entry odds must be finite and > 1.0")
    if not math.isfinite(c) or not 0.0 < c < 1.0:
        raise ValueError("Closing fair probability must be finite and in (0, 1)")
    return c - (1.0 / o)
