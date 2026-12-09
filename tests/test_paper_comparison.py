import hashlib
import json
import math
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from analysis.adjustment_layers import AdjustmentLayerEngine
from analysis.edge_calculator import Pick
from analysis.paper_comparison import (
    DampedRollingEngine, EXTRA_VARIANTS, FeeAwarePriceAnchoredCalculator,
    PriceAnchoredCalculator, PROTOCOL, VARIANTS,
    capture_comparison, evaluate_comparisons, mark_published, price_anchor,
    verify_capture, worker, _metrics,
)
from config.paths import PROJECT_ROOT
from models.core import init_db


def write(path, value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value),encoding='utf-8')


class ProbabilityTests(unittest.TestCase):
    def test_anchor_after_existing_penalty_and_input_is_immutable(self):
        pick=Pick('m','Home','Away','EPL','2099-01-01','Home Win','1X2',.7,.5,40,2,reasoning='Original')
        calc=PriceAnchoredCalculator()
        result=calc._apply_settled_reliability(pick,'D',{'D':{'1X2':{'penalty':.08,'wins':5,'losses':5,'decisions':10}}})
        self.assertAlmostEqual(result.model_prob,.56)
        self.assertAlmostEqual(result.edge_pct,12)
        self.assertEqual(pick.model_prob,.7)
        self.assertEqual(pick.reasoning,'Original')
        self.assertAlmostEqual(price_anchor(.66,1/.57),.615)
        for p,o in [(float('nan'),2),(.6,1),(.6,float('inf')),(0,2)]:
            with self.assertRaises(ValueError):price_anchor(p,o)

    def test_fee_aware_anchor_deducts_polymarket_sports_taker_fee(self):
        pick = Pick('m', 'Home', 'Away', 'EPL', '2099-01-01', 'Over 2.5', 'OU', 0.60, 0.50, 20.0, 2.0, reasoning='Orig')
        anchored = PriceAnchoredCalculator()._apply_settled_reliability(pick, 'D', {})
        fee_anchored = FeeAwarePriceAnchoredCalculator()._apply_settled_reliability(pick, 'D', {})
        # Anchored prob is 0.55 at odds 2.0 -> gross edge = +10.0%, net after 5% Polymarket sports fee (be=0.5125) = +7.3%.
        self.assertAlmostEqual(anchored.model_prob, 0.55)
        self.assertAlmostEqual(anchored.edge_pct, 10.0)
        self.assertAlmostEqual(fee_anchored.model_prob, 0.55)
        self.assertAlmostEqual(fee_anchored.edge_pct, 7.3)
        self.assertEqual(fee_anchored.quality, 'CAUTION')

    def test_damping_reexecutes_later_layers_from_the_changed_rolling_value(self):
        settings={'adjustment_layers':{}}
        engine=DampedRollingEngine(settings)
        original_rolling=AdjustmentLayerEngine._layer_rolling_blend
        seen=[]
        def rolling(self,moves,h,a,*args):
            self._record(moves,1,'Rolling blend',h,a,h+1,a+.4,'test form',active=True)
            return h+1,a+.4
        def later(moves,h,a,*args):
            seen.append((h,a));return h*1.1,a
        with patch.object(AdjustmentLayerEngine,'_layer_rolling_blend',rolling), \
             patch.object(engine,'_layer_elo_sos',side_effect=later):
            result=engine.apply({'match_id':'m','home_team':'Home','away_team':'Away','league':'EPL','kickoff':'2099-01-01'}, {'lambda_h':2,'lambda_a':1})
        self.assertEqual(seen[0],(2.5,1.2))
        self.assertAlmostEqual(result['layers'][0].home_after,2.5)
        self.assertIs(AdjustmentLayerEngine._layer_rolling_blend,original_rolling)

    def test_worker_refuses_the_live_checkout(self):
        with self.assertRaisesRegex(ValueError,'disposable frozen'):
            worker(Path('unused'),Path('unused'))


class ProspectiveReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.db=self.root/'ledger.db';self.store=self.root/'papers'
        self.now=datetime(2026,10,22,10,tzinfo=timezone.utc)
        self.kickoff=self.now-timedelta(days=1)
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute('CREATE TABLE matches(match_id TEXT PRIMARY KEY,home_team TEXT,away_team TEXT,kickoff TEXT,status TEXT,home_goals INTEGER,away_goals INTEGER)')
            c.execute('INSERT INTO matches VALUES(?,?,?,?,?,?,?)',('m','Home','Away',self.kickoff.isoformat(),'completed',2,0))

    def capture(self,name='a',kickoff=None,published=None,result_status='READY',match_id='m', **pick_fields):
        path=self.store/name;path.mkdir(parents=True)
        ko=kickoff or self.kickoff
        row={'match_id':match_id,'home_team':'Home','away_team':'Away','kickoff':ko.isoformat(),
             'market':'1X2','selection':'Home Win','odds':2.,'model_prob':.6,'stake':10.,'range_code':'D'}
        row.update(pick_fields)
        forecast=dict(row,band='D',eligible_for_scoring=True)
        data={'variants':{v:{'status':result_status,'singles':[row],'new_parleys':[],'forecasts':[forecast]} for v in VARIANTS}}
        write(path/'comparison.json',data)
        write(path/'reviewed.json',{'singles':[row]})
        files={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in path.iterdir()}
        write(path/'manifest.json',{'run_id':name,'protocol':PROTOCOL,'captured_at':(ko-timedelta(days=2)).isoformat(),'files':files})
        with patch('analysis.paper_comparison._now',return_value=published or ko-timedelta(days=1)):
            mark_published(path,name)
        return path

    def test_empty_status_does_not_write_or_touch_database(self):
        before=self.db.read_bytes()
        report=evaluate_comparisons(db_path=self.db,store=self.store,now=self.now)
        self.assertEqual(report['status'],'WAITING_FOR_FIRST_FUTURE_CARD')
        self.assertFalse(self.store.exists());self.assertEqual(before,self.db.read_bytes())

    def test_settles_exact_final_and_uses_common_pairing_without_double_counting_refresh(self):
        self.capture('a');self.capture('b')
        before=self.db.read_bytes()
        report=evaluate_comparisons(db_path=self.db,store=self.store,now=self.now)
        self.assertEqual(report['published_batches'],2)
        self.assertEqual(report['completed_weeks'],1)
        for variant in VARIANTS:
            scores=report['variants'][variant]['forecast_scores']['D']
            card=report['variants'][variant]['paper_cards']['D']
            self.assertEqual(scores['settled'],1)
            self.assertAlmostEqual(scores['brier'],.16)
            self.assertEqual(card['staked'],10);self.assertEqual(card['gross_pnl'],10)
            self.assertIsNone(card['net_pnl'])
        self.assertFalse(report['promotion_allowed'])
        self.assertEqual(before,self.db.read_bytes())
        # Fee-aware diagnostic runs automatically without altering legacy gross-only net_pnl=None contract.
        fee_diag = report['low_risk_fee_ev_trial']['current']['all_after_fee']
        self.assertEqual(fee_diag['settled'], 1)
        self.assertAlmostEqual(fee_diag['net_pnl'], 9.75, places=4)
        self.assertEqual(set(report['model_v2_challengers']), set(EXTRA_VARIANTS))

    def test_unfinished_future_wrong_identity_and_postkickoff_records_are_not_scored(self):
        for status,home in [('scheduled','Home'),('completed','Other')]:
            with closing(sqlite3.connect(self.db)) as c, c:c.execute('UPDATE matches SET status=?,home_team=?',(status,home))
            if not self.store.exists():self.capture()
            report=evaluate_comparisons(db_path=self.db,store=self.store,now=self.now)
            self.assertEqual(report['variants']['current']['paper_cards']['D']['settled'],0)
            self.assertEqual([r['match_id'] for r in report['pending_fixtures']],['m'])
        with closing(sqlite3.connect(self.db)) as c, c:c.execute("UPDATE matches SET status='completed',home_team='Home'")
        self.capture('late',published=self.kickoff+timedelta(minutes=1))
        report=evaluate_comparisons(db_path=self.db,store=self.store,now=self.now)
        self.assertEqual(report['variants']['current']['paper_cards']['D']['settled'],1)
        self.assertEqual(report['completed_weeks'],0)

    def test_integrity_failure_and_unpublished_capture_are_excluded(self):
        path=self.capture()
        (path/'comparison.json').write_text('{}')
        report=evaluate_comparisons(db_path=self.db,store=self.store,now=self.now)
        self.assertEqual(report['status'],'INTEGRITY_REVIEW_REQUIRED')
        self.assertEqual(report['published_batches'],0)
        self.assertEqual(len(report['errors']),1)
        (path/'published.json').unlink()
        report=evaluate_comparisons(db_path=self.db,store=self.store,now=self.now)
        self.assertEqual(report['published_batches'],0)

    def test_explicit_costs_are_required_for_net_results(self):
        self.capture()
        report=evaluate_comparisons(db_path=self.db,store=self.store,now=self.now)
        costs=self.root/'costs.json'
        write(costs,{'basis':'estimated','costs':{r['decision_id']:.25 for r in report['decisions']}})
        adjusted=evaluate_comparisons(db_path=self.db,store=self.store,now=self.now,costs=costs)
        for v in VARIANTS:
            self.assertAlmostEqual(adjusted['variants'][v]['paper_cards']['D']['net_pnl'],9.75)
        write(costs,{'basis':'estimated','costs':{'bad':-1}})
        with self.assertRaisesRegex(ValueError,'nonnegative'):
            evaluate_comparisons(db_path=self.db,store=self.store,now=self.now,costs=costs)

    def test_under_25_trial_uses_first_publication_and_preserves_baseline(self):
        published = datetime(2026, 12, 11, 15, tzinfo=timezone.utc)
        kickoff = published + timedelta(days=1)
        self.now = kickoff + timedelta(days=1)
        examples = [
            ("lower-edge", published, "OU", "Under 2.5", 12, 0),
            ("higher-edge-one", published, "OU", "Under 2.50", 19, 3),
            ("higher-edge-two", published, "OU", "Under 2.5", 18, 3),
            ("later-rerank", published+timedelta(hours=1), "OU", "Under 2.5", 30, 0),
            ("team-total", published+timedelta(hours=1), "TT", "Home U2.5", 22, 1),
        ]
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executemany("INSERT INTO matches VALUES (?,'Home','Away',?,'completed',?,0)",
                             [(m,kickoff.isoformat(),goals) for m,_,_,_,_,goals in examples])
        for match, stamp, market, selection, edge, _ in examples:
            self.capture(match,kickoff,stamp,match_id=match,market=market,selection=selection,edge_pct=edge)
        report = evaluate_comparisons(db_path=self.db, store=self.store, now=self.now)
        trial = report['low_risk_under_25_trial']
        forward = trial['prospective']
        omitted_ids = set(forward['omitted_decision_ids'])
        self.assertEqual({r['match_id'] for r in report['decisions'] if r['decision_id'] in omitted_ids},
                         {'lower-edge','later-rerank'})
        self.assertEqual(forward['baseline'], report['variants']['current']['paper_cards']['D'])
        self.assertEqual(forward['baseline']['gross_pnl'], 10)
        self.assertEqual(forward['cap_two']['gross_pnl'], -10)
        self.assertEqual(forward['idle_reference_stake'], 20)
        self.assertEqual(forward['completed_binding_weeks'], 1)
        self.assertEqual(trial['retrospective']['baseline']['n'], 0)
        self.assertFalse(report['promotion_allowed'])

    def test_empty_variant_cannot_complete_a_week(self):
        path=self.capture()
        data=json.loads((path/'comparison.json').read_text())
        data['variants']['rolling_form_damped']={'status':'READY','singles':[],'new_parleys':[],'forecasts':[]}
        write(path/'comparison.json',data)
        manifest=json.loads((path/'manifest.json').read_text());manifest['files']['comparison.json']=hashlib.sha256((path/'comparison.json').read_bytes()).hexdigest()
        write(path/'manifest.json',manifest)
        receipt=json.loads((path/'published.json').read_text());receipt['manifest_sha256']=hashlib.sha256((path/'manifest.json').read_bytes()).hexdigest();write(path/'published.json',receipt)
        report=evaluate_comparisons(db_path=self.db,store=self.store,now=self.now)
        self.assertEqual(report['completed_weeks'],0)
        self.assertEqual(report['paired_forecast_keys'],0)

    def test_four_distinct_completed_weeks_request_review_without_promotion(self):
        for i in range(4):
            kickoff=self.kickoff-timedelta(weeks=i)
            with closing(sqlite3.connect(self.db)) as c,c:
                c.execute('INSERT INTO matches VALUES(?,?,?,?,?,?,?)',(f'week-{i}','Home','Away',kickoff.isoformat(),'completed',2,0))
            self.capture(str(i),kickoff=kickoff,match_id=f'week-{i}')
        report=evaluate_comparisons(db_path=self.db,store=self.store,now=self.now)
        self.assertTrue(report['checkpoint_reached'])
        self.assertEqual(report['completed_weeks'],4)
        self.assertEqual(report['status'],'CHECKPOINT_REVIEW_REQUIRED')
        self.assertFalse(report['promotion_allowed'])

    def test_slip_with_a_push_uses_only_winning_legs_for_payout(self):
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute('INSERT INTO matches VALUES(?,?,?,?,?,?,?)',('n','Other','Guest',self.kickoff.isoformat(),'completed',1,1))
        path=self.capture()
        data=json.loads((path/'comparison.json').read_text())
        win=dict(data['variants']['current']['singles'][0])
        push=dict(win,match_id='n',home_team='Other',away_team='Guest',market='AH',selection='Other AH +0.0')
        for entry in data['variants'].values():
            entry['singles']=[]
            entry['new_parleys']=[{'label':'Conservative 2-leg','legs':[win,push],'odds':4,'model_prob':.36,'stake':5}]
        write(path/'comparison.json',data)
        manifest=json.loads((path/'manifest.json').read_text());manifest['files']['comparison.json']=hashlib.sha256((path/'comparison.json').read_bytes()).hexdigest();write(path/'manifest.json',manifest)
        receipt=json.loads((path/'published.json').read_text());receipt['manifest_sha256']=hashlib.sha256((path/'manifest.json').read_bytes()).hexdigest();write(path/'published.json',receipt)
        report=evaluate_comparisons(db_path=self.db,store=self.store,now=self.now)
        card=report['variants']['current']['paper_cards']['P']
        self.assertEqual(card['wins'],1);self.assertEqual(card['gross_pnl'],5)

    def test_capture_rejects_historical_backfill_and_publication_blockers(self):
        row={'kickoff':self.kickoff.isoformat()}
        draft={'input_fingerprint':'a'*64,'singles':[row],'new_parleys':[],'blockers':[]}
        with self.assertRaisesRegex(ValueError,'before kickoff'):
            capture_comparison(draft,db_path=self.db,store=self.store)
        self.assertFalse(self.store.exists())
        draft['blockers']=['stale odds']
        with self.assertRaisesRegex(ValueError,'unblocked'):capture_comparison(draft,db_path=self.db,store=self.store)

    def test_capture_preserves_time_for_imminent_official_publication(self):
        now=datetime.now(timezone.utc)
        draft={'input_fingerprint':'a'*64,'singles':[{'kickoff':(now+timedelta(seconds=10)).isoformat()}],'new_parleys':[],'blockers':[]}
        with self.assertRaisesRegex(ValueError,'preserve publication time'):
            capture_comparison(draft,db_path=self.db,store=self.store)
        self.assertFalse(self.store.exists())


class SnapshotIntegrationTests(unittest.TestCase):
    def test_real_subprocess_capture_reproduces_baseline_and_preserves_live_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'project';root.mkdir()
            for package in ('analysis','models','utils','config','dashboard','scripts','scrapers'):
                for source in (PROJECT_ROOT/package).glob('*.py'):
                    dest=root/package/source.name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source,dest)
            shutil.copyfile(PROJECT_ROOT/'main.py',root/'main.py')
            (root/'data').mkdir();db=root/'data/rollo_stake.db'
            with patch('models.core.DB_PATH',db):init_db()
            now=datetime.now(timezone.utc)
            settings={'api_football_key':'do-not-freeze-this-secret','bankroll':100,'flat_stake':10,'staking_mode':'flat','use_ranges':True,
                'default_bookmaker':'polymarket','context_gate':{'enabled':False},
                'adjustment_layers':{'enabled':False},'active_ranges':['D'],
                'ranges':{'D':{'name':'Low Risk','bankroll':100,'flat_stake':10,'min_odds':1.7,'max_odds':2.7,'max_picks':10,'min_edge':.05}}}
            write(root/'config/settings.json',settings)
            engine=AdjustmentLayerEngine(settings)
            pred=engine.apply({'home_team':'Home','away_team':'Away'}, {'lambda_h':2.,'lambda_a':1.,'model_status':'FITTED','model_league':'EPL','training_matches':40,'home_training_matches':20,'away_training_matches':20})
            with closing(sqlite3.connect(db)) as c, c:
                for i in range(3):
                    mid=f'fixture-{i}';home=f'Home{i}';away=f'Away{i}'
                    c.execute('INSERT INTO matches(match_id,home_team,away_team,league,kickoff,status) VALUES(?,?,?,?,?,?)',(mid,home,away,'EPL',(now+timedelta(days=1)).isoformat(),'scheduled'))
                    cols=[k for k in pred if k not in ('layers','match_id')]
                    c.execute('INSERT INTO predictions(match_id,'+','.join(cols)+') VALUES(?,'+','.join('?' for _ in cols)+')',[mid]+[pred[k] for k in cols])
                    c.execute('INSERT INTO odds(match_id,bookmaker,market,selection,odds,implied_prob) VALUES(?,?,?,?,?,?)',(mid,'polymarket','1X2',home+' Win',2.,.5))
                    for n in range(1,15) if i<2 else ():
                        c.execute('INSERT INTO prediction_adjustment_layers(match_id,layer_no,layer_name,home_before,away_before,home_after,away_after,note,active,evidence_state) VALUES(?,?,?,?,?,?,?,?,?,?)',(mid,n,AdjustmentLayerEngine.LAYERS[n-1][1],2.,1.,2.,1.,'fixture',0,'NO_SIGNAL'))
            preview=root/'reviewed.json'
            p=subprocess.run([sys.executable,'-E','-B',str(root/'scripts/rebuild_card.py'),'--preview',str(preview)],cwd=root,capture_output=True,text=True,timeout=45)
            self.assertEqual(p.returncode,0,p.stderr)
            draft=json.loads(preview.read_text());self.assertFalse(draft['blockers'])
            self.assertEqual(len(draft['singles']),3)
            before=db.read_bytes();settings_before=(root/'config/settings.json').read_bytes()
            run=capture_comparison(draft,db_path=db,root=root)
            verify_capture(run)
            data=json.loads((run/'comparison.json').read_text())
            self.assertEqual(data['variants']['current']['singles'],draft['singles'])
            self.assertEqual(set(data['variants']),set(VARIANTS))
            self.assertTrue(all(data['variants'][v]['status']=='READY' for v in VARIANTS),data)
            self.assertEqual(len(data['variants']['rolling_form_damped']['singles']),2)
            self.assertEqual([r['match_id'] for r in data['variants']['rolling_form_damped']['recompute_exclusions']],['fixture-2'])
            self.assertEqual(before,db.read_bytes());self.assertEqual(settings_before,(root/'config/settings.json').read_bytes())
            self.assertFalse((run/'published.json').exists())
            self.assertNotIn('do-not-freeze-this-secret',(run/'runtime/config/settings.json').read_text())
            self.assertEqual(capture_comparison(draft,db_path=db,root=root),run)
            # Exercise the real normal publication hook, not only the library.
            published=subprocess.run([sys.executable,'-E','-B',str(root/'scripts/rebuild_card.py'),'--publish-reviewed',str(preview)],cwd=root,capture_output=True,text=True,timeout=45)
            self.assertEqual(published.returncode,0,published.stderr)
            self.assertTrue((run/'published.json').exists(),published.stdout)
            with closing(sqlite3.connect(db)) as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM picks').fetchone()[0],3)
            report=evaluate_comparisons(db_path=db,now=now+timedelta(minutes=1))
            self.assertEqual(report['published_batches'],1)
            self.assertFalse(report['checkpoint_reached'])
            self.assertTrue((root/'dashboard/index.html').exists())
            self.assertEqual(len(report['pending_fixtures']),3)

    def test_model_v2_extra_variants_refit_and_evaluate_with_history_and_stats(self):
        from analysis.paper_comparison import _recompute_model_v2
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'v2.db'
            init_db(db)
            now = datetime(2026, 2, 1, 12, tzinfo=timezone.utc)
            teams = ['Alpha', 'Beta', 'Gamma', 'Delta']
            with closing(sqlite3.connect(db)) as conn, conn:
                idx = 0
                for day in range(1, 61):
                    h = teams[idx % len(teams)]
                    a = teams[(idx + 1 + (idx // 4)) % len(teams)]
                    if h == a:
                        a = teams[(idx + 1) % len(teams)]
                    mid = f'hist_{idx}'
                    ko = (now - timedelta(days=65 - day)).isoformat()
                    conn.execute(
                        "INSERT INTO matches(match_id,home_team,away_team,league,kickoff,home_goals,away_goals,status) VALUES(?,?,?,?,?,?,?,'completed')",
                        (mid, h, a, 'EPL', ko, 2 if idx % 3 else 1, 1 if idx % 2 else 0),
                    )
                    conn.execute(
                        "INSERT INTO match_stats(match_id,season,home_shots,away_shots,home_sot,away_sot,home_corners,away_corners,home_red,away_red) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (mid, '2526', 14, 9, 6, 3, 5, 4, 0, 0),
                    )
                    idx += 1
                future_ko = (now + timedelta(days=1)).isoformat()
                conn.execute(
                    "INSERT INTO matches(match_id,home_team,away_team,league,kickoff,status) VALUES(?,?,?,?,?,'scheduled')",
                    ('upcoming_1', 'Alpha', 'Beta', 'EPL', future_ko),
                )
                conn.execute(
                    "INSERT INTO predictions(match_id,lambda_h,lambda_a,prob_home_win,prob_draw,prob_away_win,prob_over_1_5,prob_over_2_5,prob_under_2_5,prob_btts_yes,calculated_at,model_status,model_league,training_matches,home_training_matches,away_training_matches) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ('upcoming_1', 1.5, 1.1, 0.45, 0.25, 0.30, 0.72, 0.50, 0.50, 0.48, now.isoformat(), 'FITTED', 'EPL', 60, 20, 20),
                )
            settings = {'adjustment_layers': {'enabled': False}}
            with patch('analysis.adjustment_layers.DB_PATH', db):
                failures, updated = _recompute_model_v2(db, settings, {'upcoming_1'}, now)
            self.assertEqual(failures, [])
            self.assertEqual(updated, 1)
            with closing(sqlite3.connect(db)) as conn:
                row = conn.execute(
                    "SELECT model_status, model_league, training_matches, lambda_h, lambda_a FROM predictions WHERE match_id='upcoming_1'"
                ).fetchone()
            self.assertEqual(row[0], 'FITTED')
            self.assertEqual(row[1], 'EPL')
            self.assertEqual(row[2], 60)
            self.assertTrue(0.3 <= row[3] <= 5.0 and 0.3 <= row[4] <= 5.0)


class PublicationIsolationTests(unittest.TestCase):
    def test_paper_only_match_can_receive_verified_results_without_an_official_bet(self):
        from scripts.import_match_results import import_results
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'ledger.db'
            with patch('models.core.DB_PATH',db):init_db()
            kickoff=(datetime.now(timezone.utc)-timedelta(hours=4)).isoformat()
            with closing(sqlite3.connect(db)) as c,c:
                c.execute('INSERT INTO matches(match_id,home_team,away_team,league,kickoff,status) VALUES(?,?,?,?,?,?)',('paper-only','Home','Away','EPL',kickoff,'scheduled'))
            csv=Path(tmp)/'verified.csv';csv.write_text('match_id,home_goals,away_goals\npaper-only,2,0\n')
            with patch('scripts.import_match_results.DB_PATH',db), \
                 patch('scripts.import_match_results.init_db'), \
                 patch('scripts.import_match_results.resolve_match_id',return_value='paper-only'):
                result=import_results(str(csv))
            self.assertEqual(result['imported'],1)
            with closing(sqlite3.connect(db)) as c:
                self.assertEqual(c.execute('SELECT status,home_goals,away_goals FROM matches').fetchone(),('completed',2,0))
                self.assertEqual(c.execute('SELECT COUNT(*) FROM picks').fetchone()[0],0)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM results').fetchone()[0],0)

    def test_paper_report_failure_preserves_successful_result_import(self):
        from scripts.import_match_results import import_results
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'ledger.db'
            with closing(sqlite3.connect(db)) as c,c:
                c.execute('CREATE TABLE matches(match_id TEXT,kickoff TEXT)')
                c.execute('INSERT INTO matches VALUES(?,?)',('m','2026-01-01 20:00'))
            csv=Path(tmp)/'results.csv';csv.write_text('match_id,home_goals,away_goals\nm,2,0\n')
            with patch('scripts.import_match_results.DB_PATH',db), \
                 patch('scripts.import_match_results.init_db'), \
                 patch('scripts.import_match_results.resolve_match_id',return_value='m'), \
                 patch('scripts.import_match_results.kickoff_result_window_elapsed',return_value=True), \
                 patch('scripts.import_match_results.update_results') as settle, \
                 patch('analysis.paper_comparison.refresh_report',side_effect=RuntimeError('paper report failed')):
                result=import_results(str(csv))
            self.assertEqual(result,{'imported':1,'skipped':0,'future_skipped':0})
            settle.assert_called_once_with('m','auto',2,0)

    def test_report_cli_cannot_overwrite_project_settings(self):
        settings=PROJECT_ROOT/'config/settings.json';before=settings.read_bytes()
        for extra in ([],['--store',str(PROJECT_ROOT)]):
            result=subprocess.run([sys.executable,'-E','-B',str(PROJECT_ROOT/'scripts/paper_comparison.py'),'report','--output',str(settings)]+extra,capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,2)
            self.assertIn('protected project inputs',result.stderr)
        self.assertEqual(before,settings.read_bytes())

    def test_paper_capture_failure_cannot_change_official_publication(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from scripts.rebuild_card import rebuild_card
        draft={'input_fingerprint':'a'*64,'singles':[{'match_id':'m'}],'new_parleys':[],'blockers':[]}
        calc=SimpleNamespace(save_range_picks=MagicMock(),bookmaker='polymarket')
        dashboard=MagicMock()
        with tempfile.TemporaryDirectory() as tmp:
            reviewed=Path(tmp)/'reviewed.json';write(reviewed,draft)
            with patch('scripts.rebuild_card.draft_card',return_value=(draft,['official-pick'],calc)), \
                 patch('scripts.rebuild_card.DB_PATH',Path(tmp)/'ledger.db'), \
                 patch('scripts.rebuild_card._input_fingerprint',return_value='a'*64), \
                 patch('scripts.rebuild_card._evidence_blockers',return_value=[]), \
                 patch('analysis.paper_comparison.capture_comparison',side_effect=RuntimeError('paper unavailable')), \
                 patch('scripts.rebuild_card.DashboardGenerator',return_value=dashboard):
                published,_=rebuild_card(reviewed=reviewed)
        self.assertEqual(published,['official-pick'])
        calc.save_range_picks.assert_called_once_with(['official-pick'])
        dashboard.generate.assert_called_once()

    def test_delayed_capture_rechecks_inputs_before_any_official_write(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from scripts.rebuild_card import rebuild_card
        draft={'input_fingerprint':'a'*64,'singles':[{'match_id':'m'}],'new_parleys':[],'blockers':[]}
        calc=SimpleNamespace(save_range_picks=MagicMock(),bookmaker='polymarket')
        with tempfile.TemporaryDirectory() as tmp:
            reviewed=Path(tmp)/'reviewed.json';write(reviewed,draft)
            with patch('scripts.rebuild_card.draft_card',return_value=(draft,[],calc)), \
                 patch('scripts.rebuild_card.DB_PATH',Path(tmp)/'ledger.db'), \
                 patch('scripts.rebuild_card._input_fingerprint',return_value='b'*64), \
                 patch('analysis.paper_comparison.capture_comparison',return_value=Path(tmp)):
                with self.assertRaisesRegex(ValueError,'Inputs changed'):
                    rebuild_card(reviewed=reviewed)
        calc.save_range_picks.assert_not_called()


if __name__=='__main__':unittest.main()
