import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from analysis.edge_calculator import EdgeCalculator, Pick, RangeConfig
from dashboard.generator import DashboardGenerator
from main import _fit_league_model, run_pipeline
from models.core import init_db
from models.dixon_coles import DixonColesModel, MatchResult, invalidate_predictions, save_prediction
from scripts.rebuild_card import _evidence_blockers, draft_card, rebuild_card
from scripts.scrape_polymarket_full import convert_all_markets, line_from_text
from utils.prediction_safety import prediction_issue, selection_issue


class ModelFitSafetyTests(unittest.TestCase):
    def test_optimizer_failure_does_not_leave_a_fitted_model(self):
        model = DixonColesModel()
        model.params = {'old': 'fit'}
        model.fit_success = True
        result = SimpleNamespace(success=False, message='iteration limit', fun=2.0, x=np.ones(5))
        with patch('models.dixon_coles.minimize', return_value=result):
            with self.assertRaisesRegex(ValueError, 'iteration limit'):
                model.fit([MatchResult('Home', 'Away', 1, 0, '2026-09-01', 'EPL')])
        self.assertFalse(model.fit_success)
        self.assertEqual(model.params, {})
        self.assertEqual(model.predict('Home', 'Away')['model_status'], 'FALLBACK')

    def test_successful_fit_still_rejects_an_unseen_team(self):
        model = DixonColesModel()
        result = SimpleNamespace(success=True, message='converged', fun=2.0, x=np.array([1., 1., 1., 1., 1.35]))
        with patch('models.dixon_coles.minimize', return_value=result), redirect_stdout(io.StringIO()):
            model.fit([MatchResult('Home', 'Away', 1, 0, '2026-09-01', 'EPL')] * 8)
        self.assertIsNone(prediction_issue(model.predict('Home', 'Away'), 'real', 'EPL'))
        self.assertIsNotNone(prediction_issue(model.predict('Home', 'New'), 'real', 'EPL'))

    def test_recovery_uses_real_history_from_the_same_league(self):
        historical = [dict(home_team='Home', away_team='Away', home_goals=1, away_goals=0,
                           date='2026-09-01', league='EPL')] * 5
        historical += [dict(home_team='Home', away_team='Other', home_goals=2, away_goals=1,
                            date='2026-09-02', league='EPL')]
        historical += [dict(home_team='Home', away_team='Away', home_goals=4, away_goals=0,
                            date='2026-09-03', league='UEFA_CL')]
        fixtures = [dict(home_team='Home', away_team='Away')]
        attempts = []

        def fit(model, matches, maxiter=100):
            attempts.append((matches, maxiter))
            if len(attempts) == 1:
                raise ValueError('iteration limit')
            model.params = {'team_index': {'Home': 0, 'Away': 1, 'Other': 2}}
            model.training_matches = len(matches)
            model.fit_success = True
            return model

        with patch.object(DixonColesModel, 'fit', fit), redirect_stdout(io.StringIO()):
            recovered = _fit_league_model(historical, fixtures, 'EPL')
        self.assertIsNotNone(recovered)
        self.assertEqual([len(a[0]) for a in attempts], [5, 6])
        self.assertEqual([a[1] for a in attempts], [100, 300])
        self.assertTrue(all(m.league == 'EPL' for matches, _ in attempts for m in matches))

    def test_exhausted_recovery_has_no_default_model(self):
        historical = [dict(home_team='Home', away_team='Away', home_goals=1, away_goals=0,
                           date='2026-09-01', league='EPL')] * 5
        with patch.object(DixonColesModel, 'fit', side_effect=ValueError('failed')) as fit, \
             redirect_stdout(io.StringIO()):
            model = _fit_league_model(historical, [dict(home_team='Home', away_team='Away')], 'EPL')
        self.assertIsNone(model)
        self.assertEqual(fit.call_count, 2)


class ProductionSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / 'safety.db'
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for module in ('models.core', 'models.dixon_coles', 'main', 'analysis.edge_calculator',
                       'dashboard.generator', 'scripts.rebuild_card'):
            self.stack.enter_context(patch(module + '.DB_PATH', self.db))
        init_db()
        self.kickoff = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        self.pred = dict(model_status='FITTED', model_league='EPL', training_matches=20,
                         home_training_matches=10, away_training_matches=10,
                         lambda_h=1.5, lambda_a=1.0, prob_home_win=.8, prob_draw=.1,
                         prob_away_win=.1, prob_over_2_5=.7, prob_under_2_5=.3,
                         prob_btts_yes=.6)

    def add_fixture(self, match_id, status='FITTED', model_league='EPL'):
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute('INSERT INTO matches(match_id,home_team,away_team,league,kickoff,status) VALUES(?,?,?,?,?,?)',
                      (match_id, 'Home', 'Away', 'EPL', self.kickoff, 'scheduled'))
            c.execute('INSERT INTO odds(match_id,bookmaker,market,selection,odds) VALUES(?,?,?,?,?)',
                      (match_id, 'polymarket', '1X2', 'Home Win', 2.0))
        save_prediction(match_id, dict(self.pred, model_status=status, model_league=model_league))

    def calculator(self):
        calc = EdgeCalculator(use_ranges=True, staking_mode='flat', bookmaker='polymarket',
                              range_configs={'D': RangeConfig('D', 'Low Risk', 100, 10, 1.7, 2.7, 10, .10)},
                              context_gate={'enabled': False})
        self.stack.enter_context(patch.object(calc, '_external_factor_adjustment', return_value=(0, [])))
        self.stack.enter_context(patch.object(calc, '_has_prediction_layer_stack', return_value=True))
        self.stack.enter_context(patch.object(calc, '_build_reasoning', return_value='Verified test prediction'))
        return calc

    def pick(self, match_id, selection='Home Win', market='1X2'):
        return Pick(match_id, 'Home', 'Away', 'EPL', self.kickoff, selection, market,
                    .8, .5, 60, 2, stake=10)

    def test_candidates_and_draft_keep_valid_picks_when_another_match_is_unsafe(self):
        for name, status, league in [('valid', 'FITTED', 'EPL'), ('unknown', 'UNKNOWN', 'EPL'),
                                     ('default', 'FALLBACK', 'EPL'), ('wrong', 'FITTED', 'LaLiga'),
                                     ('demo1', 'FITTED', 'EPL')]:
            self.add_fixture(name, status, league)
        calc = self.calculator()
        picks = calc.generate_range_picks()
        self.assertEqual([p.match_id for p in picks], ['valid'])
        self.assertEqual({p['match_id'] for p in calc.production_blocks}, {'unknown', 'default', 'wrong', 'demo1'})
        settings = {'ranges': {}, 'bankroll': 100, 'default_bookmaker': 'polymarket',
                    'context_gate': {'enabled': False}}
        with patch('scripts.rebuild_card.load_settings', return_value=settings), \
             patch('scripts.rebuild_card.EdgeCalculator', return_value=calc), \
             patch.object(DashboardGenerator, 'preview_parley_slips', return_value=[]), \
             patch.object(DashboardGenerator, 'generate'):
            draft, _, _ = draft_card()
            self.assertEqual([p['match_id'] for p in draft['singles']], ['valid'])
            self.assertEqual(draft['blockers'], [])
            self.assertEqual(len(draft['production_exclusions']), 4)
            path = Path(self.tmp.name) / 'reviewed.json'
            path.write_text(json.dumps(draft))
            with redirect_stdout(io.StringIO()):
                published, _ = rebuild_card(reviewed=path)
            self.assertEqual([p.match_id for p in published], ['valid'])
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute('SELECT match_id,status FROM picks').fetchall(), [('valid', 'pending')])

    def test_quarter_totals_are_excluded_without_losing_supported_markets(self):
        self.add_fixture('valid')
        with closing(sqlite3.connect(self.db)) as c, c:
            for market, selection in [('OU', 'Over 2.25'), ('TT', 'Home O1.75'), ('AH', 'Home AH -0.25'),
                                      ('OU', 'Over 1.5')]:
                c.execute('INSERT INTO odds(match_id,bookmaker,market,selection,odds) VALUES(?,?,?,?,?)',
                          ('valid', 'polymarket', market, selection, 2.0))
        calc = self.calculator()
        candidates = calc.generate_picks(min_edge=0)
        self.assertEqual({p.selection for p in candidates}, {'Home Win', 'Over 1.5'})
        self.assertEqual(len(calc.production_blocks), 3)

    def test_thin_team_is_rejected_at_candidate_and_save_boundaries(self):
        self.add_fixture('valid')
        self.add_fixture('thin')
        save_prediction('thin',dict(self.pred,away_training_matches=4))
        calc=self.calculator()
        self.assertEqual([p.match_id for p in calc.generate_range_picks()],['valid'])
        with self.assertRaisesRegex(ValueError,'insufficient away-team'):
            calc.save_range_picks([self.pick('thin')])
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM picks').fetchone()[0],0)

    def test_legacy_fitted_prediction_without_team_counts_is_not_reused(self):
        self.add_fixture('legacy')
        with closing(sqlite3.connect(self.db)) as conn,conn:
            conn.execute('ALTER TABLE predictions DROP COLUMN home_training_matches')
            conn.execute('ALTER TABLE predictions DROP COLUMN away_training_matches')
        self.assertEqual(self.calculator().generate_picks(),[])
        init_db()
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute('SELECT model_status,home_training_matches,away_training_matches FROM predictions').fetchone(),('FITTED',0,0))
        self.assertEqual(self.calculator().generate_picks(),[])

    def test_source_review_is_rechecked_at_publication(self):
        self.add_fixture('valid')
        now=datetime.now(timezone.utc)
        review=dict(status='reviewed',value='no_signal',source='https://club.example/news',
                    notes='Current evidence checked',observed_at=now.isoformat(),fixture_kickoff=self.kickoff)
        context={'teams':{team:{kind+'_review':dict(review) for kind in ('manager','rotation')}
                          for team in ('Home','Away')}}
        path=Path(self.tmp.name)/'context.json'
        path.write_text(json.dumps(context))
        settings={'context_gate':{'enabled':True},'adjustment_layers':{'manual_context_file':str(path)}}
        with patch('scripts.rebuild_card.load_settings',return_value=settings):
            self.assertEqual(_evidence_blockers([vars(self.pick('valid'))],'polymarket'),[])
            context['teams']['Away']['rotation_review']['observed_at']=(now-timedelta(days=8)).isoformat()
            path.write_text(json.dumps(context))
            self.assertTrue(any('Away rotation review stale' in message for message in _evidence_blockers([vars(self.pick('valid'))],'polymarket')))

    def test_context_file_edit_invalidates_reviewed_draft(self):
        self.add_fixture('valid')
        context_path=Path(self.tmp.name)/'context.json'
        context_path.write_text('{"teams":{}}')
        settings={'context_gate':{'enabled':False},'adjustment_layers':{'manual_context_file':str(context_path)},
                  'ranges':{},'bankroll':100,'default_bookmaker':'polymarket'}
        calc=self.calculator()
        with patch('scripts.rebuild_card.load_settings',return_value=settings), \
             patch('scripts.rebuild_card.EdgeCalculator',return_value=calc), \
             patch.object(DashboardGenerator,'preview_parley_slips',return_value=[]):
            draft,_,_=draft_card()
            reviewed=Path(self.tmp.name)/'reviewed.json'
            reviewed.write_text(json.dumps(draft))
            context_path.write_text('{"teams":{},"new_review":"changed"}')
            with self.assertRaisesRegex(ValueError,'no longer matches'):rebuild_card(reviewed=reviewed)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM picks').fetchone()[0],0)

    def test_save_guards_reject_manual_unsafe_singles_and_parleys(self):
        self.add_fixture('default', 'FALLBACK')
        calc = self.calculator()
        for save in (calc.save_range_picks, calc.save_picks):
            with self.assertRaisesRegex(ValueError, 'fitted-model provenance'):
                save([self.pick('default')])
        gen = DashboardGenerator(initialize=False)
        slip = dict(label='Test', odds=2., model_prob=.8, stake=5,
                    legs=[vars(self.pick('default'))])
        with self.assertRaisesRegex(ValueError, 'fitted-model provenance'):
            gen.save_parley_slips([slip])
        with closing(sqlite3.connect(self.db)) as c, c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM picks').fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM parley_slips').fetchone()[0], 0)

    def test_publication_guard_blocks_quarter_lines_and_unknown_provenance(self):
        self.add_fixture('valid')
        self.add_fixture('unknown', 'UNKNOWN')
        for pick, reason in [(self.pick('valid', 'Over 2.25', 'OU'), 'split/quarter'),
                             (self.pick('unknown'), 'fitted-model provenance')]:
            self.assertTrue(any(reason in issue for issue in _evidence_blockers([vars(pick)], 'polymarket')))
            with self.assertRaisesRegex(ValueError, reason):
                self.calculator().save_range_picks([pick])

    def test_failed_scope_invalidates_old_predictions_but_preserves_pending_picks(self):
        self.add_fixture('failed')
        self.add_fixture('valid')
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("INSERT INTO picks(match_id,status) VALUES('failed','pending')")
        with redirect_stdout(io.StringIO()):
            invalidate_predictions(['failed'])
        with closing(sqlite3.connect(self.db)) as c, c:
            states = dict(c.execute('SELECT match_id,model_status FROM predictions'))
            self.assertEqual(states, {'failed': 'UNAVAILABLE', 'valid': 'FITTED'})
            self.assertEqual(c.execute('SELECT status FROM picks').fetchone()[0], 'pending')
        # An existing pending record is retained even if new eligibility fails.
        self.calculator().save_range_picks([self.pick('failed')])
        with closing(sqlite3.connect(self.db)) as c, c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM picks').fetchone()[0], 1)

    def test_pipeline_continues_a_healthy_league_without_using_sample_history(self):
        self.add_fixture('bad')
        self.add_fixture('good')
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("UPDATE matches SET league='LaLiga' WHERE match_id='bad'")
        fixtures = [dict(match_id='bad', home_team='Home', away_team='Away', league='LaLiga', kickoff=self.kickoff),
                    dict(match_id='good', home_team='Home', away_team='Away', league='EPL', kickoff=self.kickoff)]
        model = SimpleNamespace(predict=lambda *_: dict(self.pred))
        engine = SimpleNamespace(apply=lambda _, pred: dict(pred, layers=[]))
        with patch('main.load_settings', return_value={'fixture_source': 'manual', 'fixture_days_ahead': 7}), \
             patch('main.get_upcoming_matches', return_value=fixtures), \
             patch('main._fit_league_model', side_effect=[None, model]), \
             patch('main.AdjustmentLayerEngine', return_value=engine), \
             patch('main.save_prediction_layers'), \
             patch('main.HistoricalDataLoader') as sample_loader, redirect_stdout(io.StringIO()):
            run_pipeline(skip_scrape=True)
        sample_loader.assert_not_called()
        with closing(sqlite3.connect(self.db)) as c, c:
            self.assertEqual(dict(c.execute('SELECT match_id,model_status FROM predictions')),
                             {'bad': 'UNAVAILABLE', 'good': 'FITTED'})

    def test_schema_migration_does_not_certify_legacy_forecasts(self):
        self.add_fixture('legacy', 'UNKNOWN')
        with closing(sqlite3.connect(self.db)) as c, c:
            for name in ('model_status', 'model_league', 'training_matches'):
                c.execute('ALTER TABLE predictions DROP COLUMN ' + name)
        init_db()
        with closing(sqlite3.connect(self.db)) as c, c:
            self.assertEqual(c.execute('SELECT model_status,training_matches FROM predictions').fetchone(),
                             ('UNKNOWN', 0))
        self.assertEqual(self.calculator().generate_picks(), [])

    def test_fixture_source_failure_retries_then_uses_existing_real_fixtures(self):
        self.add_fixture('good')
        fixture = dict(match_id='good', home_team='Home', away_team='Away', league='EPL', kickoff=self.kickoff)
        model = SimpleNamespace(predict=lambda *_: dict(self.pred))
        engine = SimpleNamespace(apply=lambda _, pred: dict(pred, layers=[]))
        with patch('main.load_settings', return_value={'fixture_source': 'api', 'fixture_days_ahead': 7}), \
             patch('scrapers.fixtures.FixturesFetcher') as fetcher, \
             patch('main.get_upcoming_matches', return_value=[fixture]), \
             patch('main._fit_league_model', return_value=model), \
             patch('main.AdjustmentLayerEngine', return_value=engine), \
             patch('main.save_prediction_layers'), redirect_stdout(io.StringIO()):
            fetcher.return_value.get_all_upcoming.side_effect = TimeoutError('source down')
            run_pipeline(skip_scrape=True)
        self.assertEqual(fetcher.return_value.get_all_upcoming.call_count, 2)
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute('SELECT model_status FROM predictions').fetchone()[0], 'FITTED')


class MarketLineTests(unittest.TestCase):
    def test_supported_integer_half_lines_and_rejected_split_formats(self):
        for market, selection in [('OU', 'Over 2.5'), ('TT', 'Home U1'), ('AH', 'Home AH +1.5')]:
            self.assertIsNone(selection_issue(market, selection))
        for market, selection in [('OU', 'Over 2.25'), ('TT', 'Home U1.75'), ('AH', 'Home AH -0.25'),
                                  ('OU', 'Over 2/2.5'), ('AH', 'Home AH -1/1.5'), ('OU', 'Over nonsense')]:
            self.assertIsNotNone(selection_issue(market, selection))
        self.assertIsNone(line_from_text('Total goals (2/2.5)'))

    def test_import_skips_quarters_and_keeps_supported_markets(self):
        def market(kind, title):
            return dict(sportsMarketType=kind, groupItemTitle=title, outcomes=['Over', 'Under'],
                        outcomePrices=['.5', '.5'], bestBid=.49, bestAsk=.51)
        rows, validation = convert_all_markets('real', [market('totals', 'Total (2.25)'),
                    market('soccer_team_totals', 'Home O/U 1.75'), market('totals', 'Total (2.5)')])
        self.assertEqual({r['selection'] for r in rows}, {'Over 2.5', 'Under 2.5'})
        self.assertEqual(validation['unsupported_markets'], 2)


if __name__ == '__main__':
    unittest.main()
