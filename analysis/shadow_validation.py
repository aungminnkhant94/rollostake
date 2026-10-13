"""Chronological base-model research. Never imported by production orchestration."""

import math
from datetime import timedelta

import numpy as np
from scipy.special import gammaln

from models.dixon_coles import DixonColesModel, training_sample
from utils.match_resolver import parse_kickoff_utc
from utils.prediction_safety import MIN_TEAM_TRAINING_MATCHES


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
        matches = training_sample(matches)
        if any(parse_kickoff_utc(m.date)+timedelta(minutes=105) > self.cutoff for m in matches):
            raise ValueError('Training outcome unavailable at fold cutoff')
        self._likelihood_data = None
        # Prior learned from the training fold only, never from held-out scores.
        self.defense_prior = max(.3, sum(m.away_goals for m in matches)/len(matches)) if matches else 1.0
        return super().fit(matches,maxiter=maxiter)

    def _log_likelihood(self, params, matches, team_index):
        if self._likelihood_data is None:
            home=np.array([team_index[m.home_team] for m in matches])
            away=np.array([team_index[m.away_team] for m in matches])
            hg=np.array([m.home_goals for m in matches])
            ag=np.array([m.away_goals for m in matches])
            ages=np.array([(self.cutoff-parse_kickoff_utc(m.date)).total_seconds()/86400 for m in matches])
            weights=np.exp2(-ages/self.half_life_days) if self.half_life_days else np.ones(len(matches))
            self._likelihood_data=(home,away,hg,ag,weights)
        home,away,hg,ag,weights=self._likelihood_data
        n=len(team_index)
        attack=params[:n];defense=params[n:2*n]
        lh=attack[home]*defense[away]*params[2*n]
        la=attack[away]*defense[home]
        correction=np.ones(len(matches))
        correction[(hg==0)&(ag==0)]=(1-lh*la*self.rho)[(hg==0)&(ag==0)]
        correction[(hg==0)&(ag==1)]=(1+lh*self.rho)[(hg==0)&(ag==1)]
        correction[(hg==1)&(ag==0)]=(1+la*self.rho)[(hg==1)&(ag==0)]
        correction[(hg==1)&(ag==1)]=1-self.rho
        logp=hg*np.log(lh)-lh-gammaln(hg+1)+ag*np.log(la)-la-gammaln(ag+1)
        # Preserve production's probability floor, including nonpositive tau.
        logp+=np.log(np.maximum(correction,1e-300))
        logp=np.where(correction>0,np.maximum(logp,math.log(1e-10)),math.log(1e-10))
        loss=-float(np.sum(weights*logp))
        if self.ridge:
            loss+=self.ridge*float(np.sum(np.log(attack)**2)+np.sum((np.log(defense)-math.log(self.defense_prior))**2))
        return loss


def chronological_folds(matches,start,end,step_days=28):
    if step_days<1 or end<=start:
        raise ValueError('Valid ordered fold dates and positive step required')
    cutoff=start
    while cutoff<end:
        stop=min(end,cutoff+timedelta(days=step_days))
        train=[m for m in matches if parse_kickoff_utc(m.date)+timedelta(minutes=105)<=cutoff]
        test=[m for m in matches if cutoff<=parse_kickoff_utc(m.date)<stop]
        if test:yield cutoff,train,test
        cutoff=stop


def goal_market_forecasts(prediction):
    forecasts={'OU:Over2.5':prediction['prob_over_2_5']}
    for side,rate in [('home',prediction['lambda_h']),('away',prediction['lambda_a'])]:
        forecasts[f'TT:{side}:Over0.5']=1-math.exp(-rate)
        forecasts[f'TT:{side}:Over2.5']=1-math.exp(-rate)*(1+rate+rate*rate/2)
    return forecasts


def score_forecast(prediction,match):
    expected=[int(match.home_goals>match.away_goals),int(match.home_goals==match.away_goals),int(match.home_goals<match.away_goals)]
    probs=[prediction[key] for key in ('prob_home_win','prob_draw','prob_away_win')]
    total=sum(probs)
    scores={'1X2':sum((p/total-y)**2 for p,y in zip(probs,expected))}
    for key,probability in goal_market_forecasts(prediction).items():
        if key.startswith('OU'):
            outcome=match.home_goals+match.away_goals>2.5
        else:
            outcome=(match.home_goals if ':home:' in key else match.away_goals)>(.5 if key.endswith('Over0.5') else 2.5)
        scores[key]=(probability-outcome)**2
    return scores


def supported_teams(model,match):
    return all(model.team_training_matches.get(team,0)>=MIN_TEAM_TRAINING_MATCHES
               for team in (match.home_team,match.away_team))
