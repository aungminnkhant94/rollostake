"""Evaluate frozen base-model variants without writing production data."""

import argparse
import hashlib
import io
import json
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing, redirect_stdout
from datetime import datetime,timezone
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from analysis.shadow_validation import ShadowDixonColesModel,chronological_folds,score_forecast,supported_teams
from config.paths import DB_PATH
from models.dixon_coles import MatchResult
from utils.match_history import reconcile_history
from utils.match_resolver import parse_kickoff_utc


def validate(matches,start,end,half_life=180.0,ridge=2.0,step_days=28):
    records=[];folds=[];exclusions=[]
    leagues=sorted({m.league for m in matches})
    for league in leagues:
        league_matches=[m for m in matches if m.league==league]
        for cutoff,train,test in chronological_folds(league_matches,start,end,step_days):
            if len(train)<20:
                exclusions.append(dict(league=league,cutoff=cutoff.isoformat(),reason='fewer than 20 training rows'))
                continue
            models={'baseline':ShadowDixonColesModel(cutoff),
                    'decay_shrinkage':ShadowDixonColesModel(cutoff,half_life,ridge)}
            try:
                for model in models.values():
                    with redirect_stdout(io.StringIO()):model.fit(train)
            except (ValueError,ArithmeticError) as exc:
                exclusions.append(dict(league=league,cutoff=cutoff.isoformat(),reason=str(exc)))
                continue
            retained=0
            for match in test:
                if not all(supported_teams(model,match) for model in models.values()):
                    exclusions.append(dict(league=league,kickoff=match.date,home_team=match.home_team,away_team=match.away_team,reason='thin/unseen team support'))
                    continue
                predictions={name:model.predict(match.home_team,match.away_team) for name,model in models.items()}
                records.append(dict(league=league,cutoff=cutoff.isoformat(),kickoff=match.date,
                    home_team=match.home_team,away_team=match.away_team,
                    final_score=[match.home_goals,match.away_goals],predictions=predictions,
                    scores={name:score_forecast(pred,match) for name,pred in predictions.items()}))
                retained+=1
            folds.append(dict(league=league,cutoff=cutoff.isoformat(),training_rows=models['baseline'].training_matches,
                              test_rows=len(test),retained=retained))
    aggregates=defaultdict(list)
    for row in records:
        for variant,scores in row['scores'].items():
            for market,score in scores.items():
                # Two team outcomes share a match: aggregate them per match.
                family=market.split(':')[0]+(':'+market.split(':')[-1] if market.startswith('TT') else '')
                aggregates[(variant,family)].append(score)
    metrics={}
    for (variant,market),values in aggregates.items():
        metrics.setdefault(variant,{})[market]=sum(values)/len(values)
    return dict(status='RESEARCH_ONLY_NOT_PROMOTED',parameters={'half_life_days':half_life,'ridge':ridge,'step_days':step_days},
        matches=len(records),folds=folds,mean_brier=metrics,exclusions=exclusions,records=records,
        limitations=['Base models only; historic injury/rotation/news snapshots are unavailable for a full 14-layer replay.',
                    'Current reconciled historical scores may contain source revisions; this is not a frozen prospective trial.',
                    'No historical executable odds or independent closing-price archive; no ROI, edge or staking claim.',
                    'Matched folds/support/games for both variants; no parameter search or production promotion.'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from-date',required=True)
    parser.add_argument('--to-date',required=True)
    parser.add_argument('--league',action='append',choices=['EPL','L1','Bundesliga','SerieA','LaLiga'])
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--half-life-days',type=float,default=180.)
    parser.add_argument('--ridge',type=float,default=2.)
    args=parser.parse_args()
    start=parse_kickoff_utc(args.from_date+' 00:00')
    end=parse_kickoff_utc(args.to_date+' 23:59:59')
    if start is None or end is None:parser.error('Valid dates required')
    before=hashlib.sha256(Path(DB_PATH).read_bytes()).hexdigest()
    with closing(sqlite3.connect(f'file:{Path(DB_PATH).as_posix()}?mode=ro',uri=True)) as conn:
        conn.row_factory=sqlite3.Row
        rows=reconcile_history(conn.execute("SELECT match_id,home_team,away_team,league,kickoff,home_goals,away_goals FROM matches WHERE status='completed' AND home_goals IS NOT NULL AND away_goals IS NOT NULL").fetchall())
    now=datetime.now(timezone.utc)
    matches=[MatchResult(r['home_team'],r['away_team'],r['home_goals'],r['away_goals'],r['kickoff'],r['league'])
             for r in rows if r['league'] in (args.league or ['EPL','L1','Bundesliga','SerieA','LaLiga'])
             and (ko:=parse_kickoff_utc(r['kickoff'])) is not None and ko<now
             and not str(r['match_id']).lower().startswith(('demo','sample'))]
    report=validate(matches,start,end,args.half_life_days,args.ridge)
    after=hashlib.sha256(Path(DB_PATH).read_bytes()).hexdigest()
    if before!=after:raise RuntimeError('Live database changed during validation')
    report['database_sha256']=before
    report['source_window']={'from':args.from_date,'to':args.to_date}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:report[k] for k in ('status','matches','mean_brier','limitations')},indent=2))


if __name__=='__main__':main()
