import io
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from analysis.adjustment_layers import AdjustmentLayerEngine, EVIDENCE_MISSING, EVIDENCE_NO_SIGNAL
from analysis.edge_calculator import EdgeCalculator, Pick
from dashboard.generator import DashboardGenerator
from models.core import init_db
from models.dixon_coles import DixonColesModel, MatchResult, training_sample
from scripts.import_context_reviews import merge_reviews
from scripts.import_uefa_context import _team_context
from utils.context_reviews import context_review_issue
from utils.forecast_history import forecast_record_issue, load_forecast_results, load_parley_leg_results
from utils.player_news import news_role
from utils.prediction_safety import prediction_issue, publication_issues


class InjuryRoleRegressionTests(unittest.TestCase):
    def test_positions_override_injury_text_and_unknowns_do_not_become_defenders(self):
        cases = [({'reason':'Thigh; goalkeeper'}, 'goalkeeper'),
                 ({'position':'D','reason':'calf; top scorer'}, 'defense'),
                 ({'position':'defender','reason':'hamstring'}, 'defense'),
                 ({'position':'F','reason':'calf'}, 'attack'),
                 ({'position':'M','reason':'hamstring'}, 'midfield'),
                 ({'player':'Goal Forward','reason':'calf'}, 'unknown')]
        for item, role in cases:
            with self.subTest(item=item):
                self.assertEqual(news_role(item), role)

    def test_keeper_absence_changes_opponent_scoring_not_own_attack(self):
        engine = AdjustmentLayerEngine({})
        goalkeeper = {'player':'Keeper','status':'injured','reason':'knee; goalkeeper'}
        with patch.object(engine,'_team_news_items',side_effect=[[goalkeeper],[]]), \
             patch.object(engine,'_squad_depth_note',return_value=''), \
             patch.object(engine,'_team_news_feed_fresh',return_value=True):
            moves=[]
            home,away=engine._layer_injuries(moves,1.5,1.2,'Home','Away','2026-10-20')
        self.assertEqual(home,1.5)
        self.assertAlmostEqual(away,1.224)

    def test_unknown_goal_news_has_no_invented_defensive_support(self):
        calc=EdgeCalculator(context_gate={'enabled':False})
        with patch.object(calc,'_team_news_items',side_effect=[[{'reason':'calf','status':'injured'}],[]]):
            self.assertEqual(calc._team_news_context_adjustment({'home_team':'Home','away_team':'Away'},'over'),(0.0,''))

    def test_one_sided_h2h_goals_cannot_support_match_under(self):
        calc=EdgeCalculator(context_gate={'enabled':False})
        rows=[{'home_goals':4,'away_goals':0}]*5
        with patch.object(calc,'_h2h_rows',return_value=rows):
            delta,note=calc._h2h_context_adjustment({'home_team':'Home','away_team':'Away'},'Under 2.5','OU','under')
            self.assertLess(delta,0)
            self.assertIn('downgrades',note)
            self.assertEqual(calc._h2h_context_adjustment({'home_team':'Home','away_team':'Away'},'Home O2.5','TT','over'),(0.0,''))


class ContextReviewRegressionTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime.now(timezone.utc)
        self.kickoff=(self.now+timedelta(days=2)).isoformat()

    def review(self,kind='rotation',value='no_signal'):
        return {kind+'_review':dict(status='reviewed',value=value,source='https://club.example/news',
                notes='Current squad/press-conference evidence checked.',observed_at=self.now.isoformat(),
                fixture_kickoff=self.kickoff)}

    def test_key_only_uefa_check_does_not_certify_rotation(self):
        engine=AdjustmentLayerEngine({})
        with patch.object(engine,'_team_context',return_value={'rotation_risk':'reviewed_no_signal'}), \
             patch.object(engine,'_team_all_fixtures',return_value=[]):
            moves=[]
            engine._layer_rotation(moves,1.5,1.2,'Home','Away',self.kickoff)
        self.assertEqual(moves[0].evidence_state,EVIDENCE_MISSING)

    def test_current_sourced_zero_signal_is_valid_but_wrong_fixture_stale_future_are_not(self):
        context=self.review()
        self.assertIsNone(context_review_issue(context,'rotation',self.kickoff,self.now))
        for key,value in [('fixture_kickoff',(self.now+timedelta(days=3)).isoformat()),
                          ('observed_at',(self.now-timedelta(days=8)).isoformat()),
                          ('observed_at',(self.now+timedelta(minutes=1)).isoformat()),('source','')]:
            changed={k:dict(v) for k,v in context.items()}
            changed['rotation_review'][key]=value
            self.assertIsNotNone(context_review_issue(changed,'rotation',self.kickoff,self.now))
        engine=AdjustmentLayerEngine({})
        with patch.object(engine,'_team_context',return_value=context),patch.object(engine,'_team_all_fixtures',return_value=[]):
            moves=[]
            engine._layer_rotation(moves,1.5,1.2,'Home','Away',self.kickoff)
            self.assertEqual(moves[0].evidence_state,EVIDENCE_NO_SIGNAL)

    def test_uefa_import_preserves_rotation_assessments_without_certifying_new_teams(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'context.json'
            path.write_text('{"teams":{"Home":{"rotation_risk":"high"}}}')
            observation={'upcoming_teams':['Home','Away'],'generated_at':self.now.isoformat(),
                         'source':'ESPN','observation_window':{'from':'2026-10-01','to':'2026-10-12'},'matches':[]}
            with patch('scripts.import_uefa_context.TEAM_CONTEXT_PATH',path):
                result=_team_context(observation)
            self.assertEqual(result['teams']['Home']['rotation_risk'],'high')
            self.assertNotIn('rotation_risk',result['teams']['Away'])
            self.assertNotIn('rotation_review',result['teams']['Away'])

    def test_long_club_gap_without_player_evidence_has_no_bonus_and_blocks_rest_coverage(self):
        engine=AdjustmentLayerEngine({})
        last=datetime.fromisoformat(self.kickoff)-timedelta(days=21)
        with patch.object(engine,'_last_match_time',return_value=last),patch.object(engine,'_team_context',return_value={}):
            mult,note=engine._rest_multiplier('Home',self.kickoff,False)
            self.assertEqual(mult,1.0)
            self.assertIn('no full-rest bonus',note)
            moves=[]
            engine._layer_rest_days(moves,1.5,1.2,'Home','Away',self.kickoff,{})
            self.assertEqual(moves[0].evidence_state,EVIDENCE_MISSING)
        with patch.object(engine,'_last_match_time',return_value=last), \
             patch.object(engine,'_team_context',return_value=self.review('international','clear')):
            self.assertEqual(engine._rest_multiplier('Home',self.kickoff,False)[0],1.01)

    def test_review_merge_is_scoped_and_preserves_unrelated_context(self):
        existing={'teams':{'Other':{'rotation_risk':'high'},'Home':{'euro_schedule_checked':'old'}}}
        row={'team':'Home','match_id':'m1','rotation':self.review()['rotation_review']}
        fixtures=[{'match_id':'m1','home_team':'Home','away_team':'Away','kickoff':self.kickoff}]
        result,count=merge_reviews(existing,[row],fixtures,self.now)
        self.assertEqual(count,1)
        self.assertEqual(result['teams']['Other'],existing['teams']['Other'])
        self.assertEqual(result['teams']['Home']['euro_schedule_checked'],'old')
        with self.assertRaisesRegex(ValueError,'outside exact'):
            merge_reviews(existing,[dict(row,team='Other')],fixtures,self.now)
        for changes in ({'status':'unreviewed'},{'fixture_kickoff':(self.now+timedelta(days=3)).isoformat()}):
            bad=dict(row,rotation={**row['rotation'],**changes})
            with self.assertRaises(ValueError):merge_reviews(existing,[bad],fixtures,self.now)
        self.assertNotIn('rotation_review',existing['teams']['Home'])


class ForecastCohortRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'cohort.db'
        with patch('models.core.DB_PATH',self.path):init_db()
        self.db=sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("INSERT INTO matches(match_id,home_team,away_team,league,kickoff,status) VALUES('m1','Home','Away','EPL','2026-09-01 20:00','completed')")
        self.db.commit()

    def add_single(self,index,created='2026-09-01 11:59:00',prob=.6,market='TT',result='loss'):
        self.db.execute('INSERT INTO picks(id,match_id,market,selection,odds,quality,range_code,model_prob,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
                        (index,'m1',market,'Home O0.5' if market=='TT' else 'Over 2.5',2.0,'KEEP','D',prob,created))
        self.db.execute('INSERT INTO results(pick_id,match_id,range_code,quality,result,stake,pnl,settled_at) VALUES(?,?,?,?,?,?,?,?)',
                        (index,'m1','D','KEEP',result,10,10 if result=='win' else -10,'2026-09-01 14:00:00'))
        self.db.commit()

    def test_record_time_uses_utc_while_kickoff_uses_macau(self):
        self.add_single(1)
        self.add_single(2,created='2026-09-01 12:00:00')
        self.add_single(3,created='2026-09-01 12:01:00')
        self.add_single(4,prob=None)
        self.assertEqual([row['pick_id'] for row in load_forecast_results(self.path)],[1])
        self.assertEqual(load_forecast_results(self.path,datetime(2026,9,1,13,tzinfo=timezone.utc)),[])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM results').fetchone()[0],4)

    def test_all_three_single_learners_ignore_recovered_rows(self):
        for i in range(1,14):self.add_single(i,result='win' if i<=6 else 'loss')
        for i in range(14,34):self.add_single(i,created='2026-09-02',result='win')
        with patch('analysis.edge_calculator.DB_PATH',self.path):
            calc=EdgeCalculator(context_gate={'enabled':False})
            reliability=calc._settled_market_reliability()['D']['TT']
            self.assertEqual(reliability['decisions'],13)
            before=(calc._learned_performance_adjustments(),calc._loss_trap_segments())
            self.db.execute('DELETE FROM results WHERE pick_id>=14')
            self.db.commit()
            self.assertEqual(before,(calc._learned_performance_adjustments(),calc._loss_trap_segments()))

    def test_parley_calibration_uses_leg_outcome_and_deduplicates_reused_legs(self):
        for slip,created in [(1,'2026-09-01 11:00'),(2,'2026-09-01 11:10'),(3,'2026-09-02')]:
            self.db.execute('INSERT INTO parley_slips(id,created_at,status,result,stake,pnl) VALUES(?,?,\'settled\',\'loss\',5,-5)',(slip,created))
            self.db.execute('INSERT INTO parley_legs(slip_id,match_id,market,selection,odds,model_prob,result,settled_at) VALUES(?,?,?,?,?,?,?,?)',
                            (slip,'m1','TT','Home O0.5',1.5,.8,'win','2026-09-01 14:00'))
        self.db.commit()
        rows=load_parley_leg_results(self.path)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['result'],'win')
        self.assertEqual(rows[0]['pnl'],.5)


class TeamSupportRegressionTests(unittest.TestCase):
    def test_support_counts_only_actual_capped_fit_rows(self):
        old=[MatchResult('Thin','Home',1,1,'2025-01-01','EPL')]*10
        recent=[MatchResult('Home','Away',1,0,'2026-09-01','EPL')]*200
        model=DixonColesModel()
        fit=SimpleNamespace(success=True,message='converged',fun=1.,x=np.array([1.,1.,1.,1.,1.35]))
        with patch('models.dixon_coles.minimize',return_value=fit),redirect_stdout(io.StringIO()):model.fit(old+recent)
        self.assertEqual(model.team_training_matches,{'Home':200,'Away':200})
        self.assertEqual(model.predict('Home','Thin')['away_training_matches'],0)

    def test_200_league_matches_do_not_certify_four_match_team(self):
        pred=dict(model_status='FITTED',model_league='EPL',training_matches=200,home_training_matches=24,away_training_matches=4)
        self.assertIn('away-team',prediction_issue(pred,'m1','EPL'))
        self.assertIsNone(prediction_issue(dict(pred,away_training_matches=8),'m1','EPL'))
        self.assertIsNotNone(prediction_issue({k:v for k,v in pred.items() if k!='away_training_matches'},'m1','EPL'))

    def test_training_window_orders_mixed_timezone_dates(self):
        later=MatchResult('Home','Away',1,0,'2026-09-01T12:30:00Z','EPL')
        earlier=MatchResult('Other','Away',1,0,'2026-09-01 20:00','EPL')
        self.assertEqual(training_sample([earlier,later],1),[later])


class ParleyCalibrationRegressionTests(unittest.TestCase):
    def test_leg_and_single_penalties_use_the_larger_not_the_sum(self):
        real=EdgeCalculator(context_gate={'enabled':False})
        gen=DashboardGenerator.__new__(DashboardGenerator)
        gen.settings={};gen.range_configs={}
        raw=Pick('m1','Home','Away','EPL','2099-01-01','Home O0.5','TT',.9,1/1.4,26.,1.4)
        for singles_penalty,leg_penalty in [(.02,.07),(.07,.02),(.02,0)]:
            calc=MagicMock()
            calc.context_gate_enabled=False
            calc.generate_picks.return_value=[raw]
            calc._learned_performance_adjustments.return_value={}
            calc._loss_trap_segments.return_value={}
            calc._is_hard_loss_trap.return_value=False
            calc._historical_pick_score.return_value=0.
            def evidence(code,penalty):
                return {code:{'TT':dict(penalty=penalty,wins=5,losses=9,decisions=14)}} if penalty else {}
            calc._settled_market_reliability.return_value=evidence('D',singles_penalty)
            calc._settled_parley_reliability.return_value=evidence('P',leg_penalty)
            calc._apply_settled_reliability.side_effect=real._apply_settled_reliability
            with patch('dashboard.generator.EdgeCalculator',return_value=calc):
                candidates=gen._parley_candidates()
            self.assertEqual(len(candidates),1)
            self.assertAlmostEqual(candidates[0]['model_prob'],.9-max(singles_penalty,leg_penalty))
        self.assertEqual(raw.model_prob,.9)


if __name__=='__main__':unittest.main()
