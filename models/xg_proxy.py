"""Leak-free shot-based expected goals estimator and red-card target blending.

Fits strictly on training-fold completed matches that contain Football-Data shot
statistics (shots, shots on target, corners) and converts noisy raw scores into
blended underlying-performance goal targets for Model V2 research.
"""

from __future__ import annotations

import math
from typing import Dict, Iterable, Optional, Tuple

import numpy as np
from scipy.optimize import nnls


# Conservative soccer priors used only when a training fold lacks shot stats.
# Features: [intercept, shots_on_target, shots_off_target, corners]
DEFAULT_HOME_COEFFS = np.array([0.08, 0.27, 0.035, 0.02], dtype=float)
DEFAULT_AWAY_COEFFS = np.array([0.05, 0.25, 0.030, 0.015], dtype=float)
MIN_SHOT_TRAINING_MATCHES = 25


def _valid_nonneg(value) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def _match_field(match, name: str):
    if isinstance(match, dict):
        if name in match:
            return match.get(name)
        stats = match.get("stats")
        if isinstance(stats, dict):
            return stats.get(name)
        return None
    val = getattr(match, name, None)
    if val is not None:
        return val
    stats = getattr(match, "stats", None)
    if isinstance(stats, dict):
        return stats.get(name)
    return None


def _side_features(match, side: str) -> Optional[np.ndarray]:
    shots = _valid_nonneg(_match_field(match, f"{side}_shots"))
    sot = _valid_nonneg(_match_field(match, f"{side}_sot"))
    if shots is None or sot is None:
        return None
    # Guard against malformed feeds where shots_on_target exceeds total shots.
    off_target = max(0.0, shots - sot)
    corners = _valid_nonneg(_match_field(match, f"{side}_corners"))
    if corners is None:
        corners = 0.0
    return np.array([1.0, sot, off_target, corners], dtype=float)


def _fit_ridge_nonneg(X: np.ndarray, y: np.ndarray, prior: np.ndarray, l2: float = 20.0) -> np.ndarray:
    """Solve ridge-regularized nonnegative least squares and conserve fold mean goals."""
    if len(X) < MIN_SHOT_TRAINING_MATCHES:
        return prior.copy()
    # Augment [X; sqrt(l2) * I] w ~= [y; sqrt(l2) * prior] subject to w >= 0.
    n_feat = X.shape[1]
    reg = math.sqrt(max(l2, 0.0))
    X_aug = np.vstack([X, reg * np.eye(n_feat)])
    y_aug = np.concatenate([y, reg * prior])
    try:
        weights, _ = nnls(X_aug, y_aug)
    except RuntimeError:
        return prior.copy()
    if not np.all(np.isfinite(weights)) or float(np.sum(weights)) <= 0.0:
        return prior.copy()
    # Preserve the training fold's exact mean scoring rate so xG blending never inflates lambdas.
    pred_mean = float(np.mean(X @ weights))
    target_mean = float(np.mean(y))
    if pred_mean > 1e-6 and target_mean > 0.0:
        weights = weights * (target_mean / pred_mean)
    return weights


class ShotXGModel:
    """Fold-safe shot-quality expected-goals estimator."""

    def __init__(self, l2: float = 20.0, min_xg: float = 0.05, max_xg: float = 6.0):
        self.l2 = float(l2)
        self.min_xg = float(min_xg)
        self.max_xg = float(max_xg)
        self.home_coeffs = DEFAULT_HOME_COEFFS.copy()
        self.away_coeffs = DEFAULT_AWAY_COEFFS.copy()
        self.fitted_matches = 0

    def fit(self, matches: Iterable) -> "ShotXGModel":
        """Fit home and away shot-xG weights strictly from the supplied training matches."""
        home_x, home_y = [], []
        away_x, away_y = [], []
        for match in matches:
            hg = _valid_nonneg(_match_field(match, "home_goals"))
            ag = _valid_nonneg(_match_field(match, "away_goals"))
            if hg is None or ag is None:
                continue
            fh = _side_features(match, "home")
            fa = _side_features(match, "away")
            if fh is not None and fa is not None:
                home_x.append(fh)
                home_y.append(hg)
                away_x.append(fa)
                away_y.append(ag)

        self.fitted_matches = len(home_x)
        if self.fitted_matches >= MIN_SHOT_TRAINING_MATCHES:
            self.home_coeffs = _fit_ridge_nonneg(
                np.vstack(home_x), np.array(home_y, dtype=float), DEFAULT_HOME_COEFFS, l2=self.l2
            )
            self.away_coeffs = _fit_ridge_nonneg(
                np.vstack(away_x), np.array(away_y, dtype=float), DEFAULT_AWAY_COEFFS, l2=self.l2
            )
        else:
            self.home_coeffs = DEFAULT_HOME_COEFFS.copy()
            self.away_coeffs = DEFAULT_AWAY_COEFFS.copy()
        return self

    def predict_match_xg(self, match) -> Optional[Tuple[float, float]]:
        """Return (home_shot_xg, away_shot_xg) or None if shot stats are unavailable."""
        fh = _side_features(match, "home")
        fa = _side_features(match, "away")
        if fh is None or fa is None:
            return None
        xg_h = float(np.clip(fh @ self.home_coeffs, self.min_xg, self.max_xg))
        xg_a = float(np.clip(fa @ self.away_coeffs, self.min_xg, self.max_xg))
        return xg_h, xg_a

    def training_target(
        self,
        match,
        *,
        xg_weight: float = 0.5,
        red_card_weight: float = 0.65,
    ) -> Tuple[float, float, float]:
        """Return (effective_home_goals, effective_away_goals, likelihood_weight_mult).

        Blends actual goals with shot_xg when shot stats are available, and
        downweights matches with red cards so 10v11 scores distort 11v11 team
        ratings less.
        """
        w = float(xg_weight)
        rc_w = float(red_card_weight)
        if not (0.0 <= w <= 1.0):
            raise ValueError("xg_weight must lie in [0, 1]")
        if not (0.0 < rc_w <= 1.0):
            raise ValueError("red_card_weight must lie in (0, 1]")

        hg = float(_match_field(match, "home_goals"))
        ag = float(_match_field(match, "away_goals"))

        if w > 0.0:
            xg = self.predict_match_xg(match)
            if xg is not None:
                hg = (1.0 - w) * hg + w * xg[0]
                ag = (1.0 - w) * ag + w * xg[1]

        hr = _valid_nonneg(_match_field(match, "home_red")) or 0.0
        ar = _valid_nonneg(_match_field(match, "away_red")) or 0.0
        total_reds = int(round(hr + ar))
        weight_mult = (rc_w ** min(total_reds, 2)) if total_reds > 0 else 1.0
        return hg, ag, weight_mult
