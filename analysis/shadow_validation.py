"""Chronological base-model research. Never imported by production orchestration."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from typing import Dict, List, Optional

import numpy as np
from scipy.optimize import minimize
from scipy.special import gammaln

from models.dixon_coles import DixonColesModel, MatchResult, training_sample
from models.xg_proxy import ShotXGModel
from utils.market_math import (
    DEFAULT_POLYMARKET_SPORTS_FEE_RATE,
    anchor_probability,
    binary_clv,
    devig_power,
    net_ev_fraction,
)
from utils.match_resolver import freeze_fixture_timezone, parse_kickoff_utc
from utils.prediction_safety import MIN_TEAM_TRAINING_MATCHES


@dataclass
class EnrichedMatchResult(MatchResult):
    """MatchResult with optional Football-Data match stats and sharp book odds."""

    stats: Optional[Dict] = None


_GOAL_RANGE = np.arange(11, dtype=float)
_GOAL_FACT = np.array([math.factorial(k) for k in range(11)], dtype=float)
_UNDER_25_MASK = (_GOAL_RANGE[:, None] + _GOAL_RANGE[None, :]) <= 2


def _dc_loss_and_grad(
    params,
    n_teams: int,
    home: np.ndarray,
    away: np.ndarray,
    raw_hg: np.ndarray,
    raw_ag: np.ndarray,
    eff_hg: np.ndarray,
    eff_ag: np.ndarray,
    weights: np.ndarray,
    rho: float,
    ridge: float,
    defense_prior: float,
):
    """Exact vectorized Dixon-Coles quasi-Poisson negative log-likelihood and gradient."""
    attack = params[:n_teams]
    defense = params[n_teams:2 * n_teams]
    home_adv = params[2 * n_teams]

    lh = attack[home] * defense[away] * home_adv
    la = attack[away] * defense[home]

    m00 = (raw_hg == 0) & (raw_ag == 0)
    m01 = (raw_hg == 0) & (raw_ag == 1)
    m10 = (raw_hg == 1) & (raw_ag == 0)
    m11 = (raw_hg == 1) & (raw_ag == 1)

    correction = np.ones(len(home), dtype=float)
    correction[m00] = (1.0 - lh * la * rho)[m00]
    correction[m01] = (1.0 + lh * rho)[m01]
    correction[m10] = (1.0 + la * rho)[m10]
    correction[m11] = 1.0 - rho

    floor_val = math.log(1e-10)
    raw_logp = (
        eff_hg * np.log(lh) - lh - gammaln(eff_hg + 1.0)
        + eff_ag * np.log(la) - la - gammaln(eff_ag + 1.0)
        + np.log(np.maximum(correction, 1e-300))
    )
    active = (correction > 0) & (raw_logp > floor_val)
    logp = np.where(active, raw_logp, floor_val)

    loss = -float(np.sum(weights * logp))

    dlogp_dlh = (eff_hg / lh) - 1.0
    dlogp_dla = (eff_ag / la) - 1.0
    if np.any(m00):
        c00 = np.where(m00 & active, correction, 1.0)
        dlogp_dlh = np.where(m00, dlogp_dlh - (la * rho) / c00, dlogp_dlh)
        dlogp_dla = np.where(m00, dlogp_dla - (lh * rho) / c00, dlogp_dla)
    if np.any(m01):
        c01 = np.where(m01 & active, correction, 1.0)
        dlogp_dlh = np.where(m01, dlogp_dlh + rho / c01, dlogp_dlh)
    if np.any(m10):
        c10 = np.where(m10 & active, correction, 1.0)
        dlogp_dla = np.where(m10, dlogp_dla + rho / c10, dlogp_dla)

    gh = np.where(active, -weights * dlogp_dlh, 0.0)
    ga = np.where(active, -weights * dlogp_dla, 0.0)

    grad = np.zeros_like(params, dtype=float)
    np.add.at(grad[:n_teams], home, gh * (lh / attack[home]))
    np.add.at(grad[:n_teams], away, ga * (la / attack[away]))
    np.add.at(grad[n_teams:2 * n_teams], away, gh * (lh / defense[away]))
    np.add.at(grad[n_teams:2 * n_teams], home, ga * (la / defense[home]))
    grad[2 * n_teams] = float(np.sum(gh * (lh / home_adv)))

    if ridge:
        log_a = np.log(attack)
        log_d = np.log(defense) - math.log(defense_prior)
        loss += ridge * float(np.sum(log_a ** 2) + np.sum(log_d ** 2))
        grad[:n_teams] += (2.0 * ridge * log_a) / attack
        grad[n_teams:2 * n_teams] += (2.0 * ridge * log_d) / defense

    return loss, grad


class ShadowDixonColesModel(DixonColesModel):
    """Fast equivalent baseline likelihood plus explicit research-only options."""

    def __init__(self, cutoff, half_life_days=0.0, ridge=0.0):
        super().__init__()
        if half_life_days < 0 or ridge < 0:
            raise ValueError('Research weights must be nonnegative')
        self.cutoff = cutoff
        self.half_life_days = half_life_days
        self.ridge = ridge
        self._likelihood_data = None

    def fit(self, matches, maxiter=300):
        self.fit_success = False
        self.params = {}
        self.teams = set()
        self.training_matches = 0
        self.team_training_matches = {}
        self.model_league = None
        if not matches:
            raise ValueError('Cannot fit an empty history')
        matches = training_sample(matches)
        if any(parse_kickoff_utc(m.date) + timedelta(minutes=105) > self.cutoff for m in matches):
            raise ValueError('Training outcome unavailable at fold cutoff')
        self._likelihood_data = None
        # Prior learned from the training fold only, never from held-out scores.
        self.defense_prior = max(.3, sum(m.away_goals for m in matches) / len(matches)) if matches else 1.0

        for match in matches:
            self.teams.add(match.home_team)
            self.teams.add(match.away_team)
        team_index = {team: i for i, team in enumerate(sorted(self.teams))}
        n_teams = len(team_index)

        home = np.array([team_index[m.home_team] for m in matches], dtype=int)
        away = np.array([team_index[m.away_team] for m in matches], dtype=int)
        hg = np.array([m.home_goals for m in matches], dtype=int)
        ag = np.array([m.away_goals for m in matches], dtype=int)
        ages = np.array([(self.cutoff - parse_kickoff_utc(m.date)).total_seconds() / 86400 for m in matches])
        weights = np.exp2(-ages / self.half_life_days) if self.half_life_days else np.ones(len(matches))
        self._likelihood_data = (home, away, hg, ag, weights)

        x0 = np.ones(2 * n_teams + 1)
        x0[2 * n_teams] = 1.35
        bounds = [(0.1, 3.0)] * (2 * n_teams) + [(1.0, 2.0)]
        result = minimize(
            lambda p: _dc_loss_and_grad(
                p, n_teams, home, away, hg, ag, hg.astype(float), ag.astype(float),
                weights, self.rho, self.ridge, self.defense_prior,
            ),
            x0,
            method='L-BFGS-B',
            jac=True,
            bounds=bounds,
            options={'maxiter': maxiter},
        )
        if not result.success or not np.isfinite(result.fun) or not np.all(np.isfinite(result.x)):
            raise ValueError(f'Model optimization failed: {result.message}')

        self.params = {
            'attack': result.x[:n_teams],
            'defense': result.x[n_teams:2 * n_teams],
            'home_advantage': result.x[2 * n_teams],
            'rho': self.rho,
            'team_index': team_index,
        }
        self.fit_success = True
        self.training_matches = len(matches)
        self.team_training_matches = dict(Counter(
            team for match in matches for team in (match.home_team, match.away_team)
        ))
        leagues = {match.league for match in matches}
        self.model_league = next(iter(leagues)) if len(leagues) == 1 else None
        return self

    def _log_likelihood(self, params, matches, team_index):
        if self._likelihood_data is None:
            home = np.array([team_index[m.home_team] for m in matches])
            away = np.array([team_index[m.away_team] for m in matches])
            hg = np.array([m.home_goals for m in matches])
            ag = np.array([m.away_goals for m in matches])
            ages = np.array([(self.cutoff - parse_kickoff_utc(m.date)).total_seconds() / 86400 for m in matches])
            weights = np.exp2(-ages / self.half_life_days) if self.half_life_days else np.ones(len(matches))
            self._likelihood_data = (home, away, hg, ag, weights)
        home, away, hg, ag, weights = self._likelihood_data
        loss, _ = _dc_loss_and_grad(
            params, len(team_index), home, away, hg, ag, hg.astype(float), ag.astype(float),
            weights, self.rho, self.ridge, getattr(self, 'defense_prior', 1.0),
        )
        return loss

    def predict(self, home_team: str, away_team: str) -> Dict:
        """Exact vectorized equivalent of DixonColesModel.predict()."""
        if not self.params:
            team_index = {}
            rho = self.rho
        else:
            team_index = self.params['team_index']
            rho = self.params['rho']

        if home_team not in team_index or away_team not in team_index:
            lambda_h = self.avg_goals_home
            lambda_a = self.avg_goals_away
        else:
            i = team_index[home_team]
            j = team_index[away_team]
            lambda_h = float(self.params['attack'][i] * self.params['defense'][j] * self.params['home_advantage'])
            lambda_a = float(self.params['attack'][j] * self.params['defense'][i])

        ph = np.exp(-lambda_h) * np.power(lambda_h, _GOAL_RANGE) / _GOAL_FACT
        pa = np.exp(-lambda_a) * np.power(lambda_a, _GOAL_RANGE) / _GOAL_FACT
        probs = np.outer(ph, pa)
        probs[0, 0] *= max(0.0, 1.0 - lambda_h * lambda_a * rho)
        probs[0, 1] *= max(0.0, 1.0 + lambda_h * rho)
        probs[1, 0] *= max(0.0, 1.0 + lambda_a * rho)
        probs[1, 1] *= max(0.0, 1.0 - rho)
        probs /= probs.sum()

        prob_home = float(np.sum(np.tril(probs, -1)))
        prob_draw = float(np.sum(np.diag(probs)))
        prob_away = float(np.sum(np.triu(probs, 1)))
        prob_over_1_5 = float(1.0 - probs[0, 0] - probs[1, 0] - probs[0, 1])
        prob_under_2_5 = float(probs[_UNDER_25_MASK].sum())
        prob_over_2_5 = float(1.0 - prob_under_2_5)
        prob_btts = float(probs[1:, 1:].sum())

        return {
            'model_status': 'FITTED' if self.fit_success and home_team in team_index and away_team in team_index else 'FALLBACK',
            'model_league': self.model_league,
            'training_matches': self.training_matches,
            'home_training_matches': self.team_training_matches.get(home_team, 0),
            'away_training_matches': self.team_training_matches.get(away_team, 0),
            'lambda_h': round(lambda_h, 3),
            'lambda_a': round(lambda_a, 3),
            'prob_home_win': round(prob_home, 3),
            'prob_draw': round(prob_draw, 3),
            'prob_away_win': round(prob_away, 3),
            'prob_over_1_5': round(prob_over_1_5, 3),
            'prob_over_2_5': round(prob_over_2_5, 3),
            'prob_under_2_5': round(prob_under_2_5, 3),
            'prob_btts_yes': round(prob_btts, 3),
        }


class ModelV2DixonColes(ShadowDixonColesModel):
    """Research Model V2: time-decay + L2 ridge + fold-safe shot-xG blend + red-card dampening."""

    def __init__(
        self,
        cutoff,
        half_life_days: float = 180.0,
        ridge: float = 2.0,
        xg_weight: float = 0.50,
        red_card_weight: float = 0.65,
        history_limit: int = 380,
    ):
        super().__init__(cutoff, half_life_days=half_life_days, ridge=ridge)
        if not (0.0 <= xg_weight <= 1.0):
            raise ValueError('xg_weight must lie in [0, 1]')
        if not (0.0 < red_card_weight <= 1.0):
            raise ValueError('red_card_weight must lie in (0, 1]')
        if history_limit < 20:
            raise ValueError('history_limit must be at least 20')
        self.xg_weight = float(xg_weight)
        self.red_card_weight = float(red_card_weight)
        self.history_limit = int(history_limit)
        self.xg_model = ShotXGModel()
        self._v2_data = None

    def fit(self, matches, maxiter=300):
        self.fit_success = False
        self.params = {}
        self.teams = set()
        self.training_matches = 0
        self.team_training_matches = {}
        self.model_league = None
        self._v2_data = None
        if not matches:
            raise ValueError('Cannot fit an empty history')

        matches = training_sample(matches, limit=self.history_limit)
        if any(parse_kickoff_utc(m.date) + timedelta(minutes=105) > self.cutoff for m in matches):
            raise ValueError('Training outcome unavailable at fold cutoff')

        # Fit shot-xG strictly inside this fold's training matches (zero leakage).
        self.xg_model = ShotXGModel().fit(matches)

        for match in matches:
            self.teams.add(match.home_team)
            self.teams.add(match.away_team)
        team_index = {team: i for i, team in enumerate(sorted(self.teams))}
        n_teams = len(team_index)

        home = np.array([team_index[m.home_team] for m in matches], dtype=int)
        away = np.array([team_index[m.away_team] for m in matches], dtype=int)
        raw_hg = np.array([m.home_goals for m in matches], dtype=int)
        raw_ag = np.array([m.away_goals for m in matches], dtype=int)

        eff_hg = np.empty(len(matches), dtype=float)
        eff_ag = np.empty(len(matches), dtype=float)
        rc_mult = np.empty(len(matches), dtype=float)
        for idx, match in enumerate(matches):
            th, ta, wm = self.xg_model.training_target(
                match, xg_weight=self.xg_weight, red_card_weight=self.red_card_weight
            )
            eff_hg[idx] = th
            eff_ag[idx] = ta
            rc_mult[idx] = wm

        ages = np.array([(self.cutoff - parse_kickoff_utc(m.date)).total_seconds() / 86400.0 for m in matches])
        decay = np.exp2(-ages / self.half_life_days) if self.half_life_days else np.ones(len(matches))
        weights = decay * rc_mult

        # Weighted training-fold prior for away-goal defense baseline.
        w_sum = float(np.sum(weights))
        self.defense_prior = max(0.3, float(np.sum(weights * eff_ag) / w_sum)) if w_sum > 0 else 1.0
        self._v2_data = (home, away, raw_hg, raw_ag, eff_hg, eff_ag, weights)

        param_count = 2 * n_teams + (2 if self.fit_rho else 1)
        x0 = np.ones(param_count)
        x0[2 * n_teams] = 1.35
        if self.fit_rho:
            x0[2 * n_teams + 1] = self.rho
        bounds = [(0.1, 3.0)] * (2 * n_teams) + [(1.0, 2.0)]
        if self.fit_rho:
            bounds.append((-0.3, 0.0))

        result = minimize(
            self._v2_loss_and_grad,
            x0,
            args=(n_teams,),
            method='L-BFGS-B',
            jac=True,
            bounds=bounds,
            options={'maxiter': maxiter},
        )
        if not result.success or not np.isfinite(result.fun) or not np.all(np.isfinite(result.x)):
            raise ValueError(f'Model V2 optimization failed: {result.message}')

        self.params = {
            'attack': result.x[:n_teams],
            'defense': result.x[n_teams:2 * n_teams],
            'home_advantage': result.x[2 * n_teams],
            'rho': result.x[2 * n_teams + 1] if self.fit_rho else self.rho,
            'team_index': team_index,
        }
        self.fit_success = True
        self.training_matches = len(matches)
        self.team_training_matches = dict(Counter(
            team for match in matches for team in (match.home_team, match.away_team)
        ))
        leagues = {match.league for match in matches}
        self.model_league = next(iter(leagues)) if len(leagues) == 1 else None
        return self

    def _v2_loss_and_grad(self, params, n_teams: int):
        home, away, raw_hg, raw_ag, eff_hg, eff_ag, weights = self._v2_data
        return _dc_loss_and_grad(
            params, n_teams, home, away, raw_hg, raw_ag, eff_hg, eff_ag,
            weights, self.rho, self.ridge, self.defense_prior,
        )


def chronological_folds(matches, start, end, step_days=28):
    if step_days < 1 or end <= start:
        raise ValueError('Valid ordered fold dates and positive step required')
    cutoff = start
    while cutoff < end:
        stop = min(end, cutoff + timedelta(days=step_days))
        train = [m for m in matches if parse_kickoff_utc(m.date) + timedelta(minutes=105) <= cutoff]
        test = [m for m in matches if cutoff <= parse_kickoff_utc(m.date) < stop]
        if test:
            yield cutoff, train, test
        cutoff = stop


def goal_market_forecasts(prediction):
    forecasts = {'OU:Over2.5': prediction['prob_over_2_5']}
    if 'prob_btts_yes' in prediction:
        forecasts['BTTS:Yes'] = prediction['prob_btts_yes']
    for side, rate in [('home', prediction['lambda_h']), ('away', prediction['lambda_a'])]:
        forecasts[f'TT:{side}:Over0.5'] = 1 - math.exp(-rate)
        forecasts[f'TT:{side}:Over2.5'] = 1 - math.exp(-rate) * (1 + rate + rate * rate / 2)
    return forecasts


def _binary_log_loss(probability: float, outcome: bool) -> float:
    p = min(max(float(probability), 1e-9), 1.0 - 1e-9)
    return -math.log(p if outcome else 1.0 - p)


def score_forecast(prediction, match):
    """Return per-market Brier scores (backward-compatible return schema)."""
    expected = [
        int(match.home_goals > match.away_goals),
        int(match.home_goals == match.away_goals),
        int(match.home_goals < match.away_goals),
    ]
    probs = [prediction[key] for key in ('prob_home_win', 'prob_draw', 'prob_away_win')]
    total = sum(probs)
    scores = {'1X2': sum((p / total - y) ** 2 for p, y in zip(probs, expected))}
    for key, probability in goal_market_forecasts(prediction).items():
        if key.startswith('OU'):
            outcome = match.home_goals + match.away_goals > 2.5
        elif key.startswith('BTTS'):
            outcome = match.home_goals > 0 and match.away_goals > 0
        else:
            outcome = (match.home_goals if ':home:' in key else match.away_goals) > (.5 if key.endswith('Over0.5') else 2.5)
        scores[key] = (probability - outcome) ** 2
    return scores


def score_log_loss(prediction, match):
    """Return per-market log-loss scores for proper-scoring comparison."""
    expected_idx = 0 if match.home_goals > match.away_goals else (1 if match.home_goals == match.away_goals else 2)
    probs = [prediction[key] for key in ('prob_home_win', 'prob_draw', 'prob_away_win')]
    total = sum(probs)
    norm = [p / total for p in probs]
    losses = {'1X2': -math.log(max(1e-9, min(1.0 - 1e-9, norm[expected_idx])))}
    for key, probability in goal_market_forecasts(prediction).items():
        if key.startswith('OU'):
            outcome = match.home_goals + match.away_goals > 2.5
        elif key.startswith('BTTS'):
            outcome = match.home_goals > 0 and match.away_goals > 0
        else:
            outcome = (match.home_goals if ':home:' in key else match.away_goals) > (.5 if key.endswith('Over0.5') else 2.5)
        losses[key] = _binary_log_loss(probability, outcome)
    return losses


def expected_calibration_error(pairs: List[tuple[float, bool]], n_bins: int = 10) -> Optional[float]:
    """Compute weighted Expected Calibration Error (ECE) over (prob, outcome) pairs."""
    if not pairs:
        return None
    total = len(pairs)
    ece = 0.0
    for b in range(n_bins):
        lo = b / n_bins
        hi = (b + 1) / n_bins + (1e-9 if b == n_bins - 1 else 0.0)
        bucket = [(p, y) for p, y in pairs if lo <= p < hi]
        if not bucket:
            continue
        mean_p = sum(p for p, _ in bucket) / len(bucket)
        obs = sum(1.0 for _, y in bucket if y) / len(bucket)
        ece += (len(bucket) / total) * abs(mean_p - obs)
    return ece


def sharp_market_probs(stats: Optional[Dict]) -> Dict[str, Dict]:
    """Extract Power-devigged sharp opening and closing probabilities from match_stats."""
    if not stats:
        return {}
    out: Dict[str, Dict] = {}
    for prefix, label in (
        ('pinnacle_open', 'pinnacle_open'),
        ('pinnacle_close', 'pinnacle_close'),
        ('betfair_close', 'betfair_close'),
        ('avg_close', 'avg_close'),
    ):
        o1x2 = (stats.get(f'{prefix}_home'), stats.get(f'{prefix}_draw'), stats.get(f'{prefix}_away'))
        if all(v is not None for v in o1x2):
            probs = devig_power(o1x2)
            if probs is not None:
                out.setdefault(label, {})['1X2'] = {
                    'odds': o1x2,
                    'probs': {'prob_home_win': probs[0], 'prob_draw': probs[1], 'prob_away_win': probs[2]},
                }
        o_ou = (stats.get(f'{prefix}_over25'), stats.get(f'{prefix}_under25'))
        if all(v is not None for v in o_ou):
            probs = devig_power(o_ou)
            if probs is not None:
                out.setdefault(label, {})['OU25'] = {
                    'odds': o_ou,
                    'probs': {'prob_over_2_5': probs[0], 'prob_under_2_5': probs[1]},
                }
    return out


def anchor_prediction_with_open(
    prediction: Dict,
    sharp: Dict[str, Dict],
    *,
    model_weight: float = 0.5,
    mode: str = 'linear',
) -> Optional[Dict]:
    """Blend a model prediction with Pinnacle opening fair probabilities (no closing leakage)."""
    open_data = sharp.get('pinnacle_open')
    if not open_data:
        return None
    blended = dict(prediction)
    if '1X2' in open_data:
        m = open_data['1X2']['probs']
        h = anchor_probability(max(1e-6, min(1 - 1e-6, prediction['prob_home_win'])), m['prob_home_win'], model_weight, mode)
        d = anchor_probability(max(1e-6, min(1 - 1e-6, prediction['prob_draw'])), m['prob_draw'], model_weight, mode)
        a = anchor_probability(max(1e-6, min(1 - 1e-6, prediction['prob_away_win'])), m['prob_away_win'], model_weight, mode)
        s = h + d + a
        blended['prob_home_win'] = h / s
        blended['prob_draw'] = d / s
        blended['prob_away_win'] = a / s
    if 'OU25' in open_data:
        m = open_data['OU25']['probs']
        o25 = anchor_probability(max(1e-6, min(1 - 1e-6, prediction['prob_over_2_5'])), m['prob_over_2_5'], model_weight, mode)
        blended['prob_over_2_5'] = o25
        blended['prob_under_2_5'] = 1.0 - o25
    return blended


def evaluate_opening_bet_simulation(
    records: List[Dict],
    variant: str,
    *,
    min_odds: float = 1.70,
    max_odds: float = 2.70,
    min_prob: float = 0.55,
    min_edge: float = 0.05,
    max_edge: Optional[float] = None,
    fee_rate: float = DEFAULT_POLYMARKET_SPORTS_FEE_RATE,
    require_net_ev_positive: bool = False,
    markets: tuple[str, ...] = ('OU25', '1X2'),
) -> Dict:
    """Simulate flat $10 opening-line bets scored against outcomes + Pinnacle closing CLV."""
    bets = []
    for row in records:
        pred = row['predictions'].get(variant)
        sharp = row.get('sharp') or {}
        open_data = sharp.get('pinnacle_open') or {}
        close_data = sharp.get('pinnacle_close') or {}
        if not pred or not open_data:
            continue
        hg, ag = row['final_score']
        candidates = []
        if 'OU25' in markets and 'OU25' in open_data:
            o_over, o_under = open_data['OU25']['odds']
            close_ou = (close_data.get('OU25') or {}).get('probs') or {}
            candidates.append(('OU25', 'Over 2.5', float(pred['prob_over_2_5']), o_over, (hg + ag) > 2.5, close_ou.get('prob_over_2_5')))
            candidates.append(('OU25', 'Under 2.5', 1.0 - float(pred['prob_over_2_5']), o_under, (hg + ag) < 2.5, close_ou.get('prob_under_2_5')))
        if '1X2' in markets and '1X2' in open_data:
            o_h, _o_d, o_a = open_data['1X2']['odds']
            close_1x2 = (close_data.get('1X2') or {}).get('probs') or {}
            candidates.append(('1X2', 'Home Win', float(pred['prob_home_win']), o_h, hg > ag, close_1x2.get('prob_home_win')))
            candidates.append(('1X2', 'Away Win', float(pred['prob_away_win']), o_a, ag > hg, close_1x2.get('prob_away_win')))

        # Pick at most one best-edge qualifying selection per match (matching production rule).
        best = None
        for mkt, sel, prob, odds, won, close_fair in candidates:
            if not (min_odds <= odds <= max_odds) or prob < min_prob:
                continue
            raw_edge = prob * odds - 1.0
            if raw_edge < min_edge:
                continue
            if max_edge is not None and raw_edge >= max_edge:
                continue
            net_ev = net_ev_fraction(min(max(prob, 1e-6), 1 - 1e-6), odds, fee_rate=fee_rate)
            if require_net_ev_positive and net_ev <= 0.0:
                continue
            if best is None or raw_edge > best['raw_edge']:
                ask = 1.0 / odds
                fee_cost = 10.0 * fee_rate * (1.0 - ask)
                gross_pnl = 10.0 * (odds - 1.0) if won else -10.0
                best = {
                    'market': mkt,
                    'selection': sel,
                    'prob': prob,
                    'odds': odds,
                    'raw_edge': raw_edge,
                    'net_ev': net_ev,
                    'won': won,
                    'gross_pnl': gross_pnl,
                    'net_pnl': gross_pnl - fee_cost,
                    'clv': binary_clv(odds, close_fair) if close_fair is not None else None,
                }
        if best is not None:
            bets.append(best)

    n = len(bets)
    if n == 0:
        return {'bets': 0, 'wins': 0, 'losses': 0, 'hit_rate': None, 'gross_roi': None, 'net_roi': None, 'mean_clv': None}
    wins = sum(1 for b in bets if b['won'])
    staked = 10.0 * n
    gross_pnl = sum(b['gross_pnl'] for b in bets)
    net_pnl = sum(b['net_pnl'] for b in bets)
    clvs = [b['clv'] for b in bets if b['clv'] is not None]
    return {
        'bets': n,
        'wins': wins,
        'losses': n - wins,
        'hit_rate': wins / n,
        'avg_model_prob': sum(b['prob'] for b in bets) / n,
        'avg_book_prob': sum(1.0 / b['odds'] for b in bets) / n,
        'gross_pnl': round(gross_pnl, 2),
        'gross_roi': gross_pnl / staked,
        'net_pnl_after_pm_fee': round(net_pnl, 2),
        'net_roi_after_pm_fee': net_pnl / staked,
        'mean_clv': (sum(clvs) / len(clvs)) if clvs else None,
        'clv_n': len(clvs),
    }


def supported_teams(model, match):
    return all(
        model.team_training_matches.get(team, 0) >= MIN_TEAM_TRAINING_MATCHES
        for team in (match.home_team, match.away_team)
    )
