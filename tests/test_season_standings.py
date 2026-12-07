import json
import tempfile
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from analysis.adjustment_layers import AdjustmentLayerEngine, EVIDENCE_MISSING, EVIDENCE_NO_SIGNAL
from analysis.edge_calculator import EdgeCalculator
from scripts.fetch_league_standings import parse_standings
from scripts.rebuild_card import _input_fingerprint


class SeasonStandingsRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'standings.json'
        self.now = datetime.now(timezone.utc)
        self.kickoff = (self.now + timedelta(days=2)).isoformat()
        self.table = {'Home': dict(played=6, rank=10, points=8, gf=6, ga=6, ppg=8/6),
                      'Away': dict(played=6, rank=1, points=16, gf=15, ga=4, ppg=16/6)}
        for rank in range(2, 21):
            if rank != 10:
                self.table[f'Team {rank}'] = dict(played=6, rank=rank, points=7, gf=6, ga=6, ppg=7/6)
        self.snapshot = {'version': 1, 'leagues': {'EPL': {
            'season': 2026, 'source_url': 'https://site.web.api.espn.com/standings?season=2026',
            'observed_at': (self.now - timedelta(minutes=1)).isoformat(), 'table': self.table}},
            'fixtures': {'fixture': {'league': 'EPL', 'season': 2026, 'kickoff': self.kickoff,
                                     'home_team': 'Home', 'away_team': 'Away'}}}
        self.engine = AdjustmentLayerEngine({'adjustment_layers': {'standings_file': str(self.path)}})
        self.engine._current_match_id = 'fixture'
        self.engine._current_match_key = ('Home', 'Away', self.kickoff[:10])
        # Historic dominance must not masquerade as this season's table.
        old = [{'home_team': 'Home', 'away_team': 'Old opponent', 'home_goals': 4,
                'away_goals': 0, '_kickoff_utc': self.now - timedelta(days=400+i)} for i in range(7)]
        self.history = patch.object(self.engine, '_history_rows', return_value=old)
        self.history.start()
        self.addCleanup(self.history.stop)
        self.write()

    def write(self):
        self.path.write_text(json.dumps(self.snapshot), encoding='utf-8')

    def test_automatic_motivation_uses_authoritative_fixture_season_not_all_history(self):
        self.assertEqual(self.engine._motivation_multiplier('Home', 'EPL', self.kickoff), (1.0, ''))
        self.assertEqual(self.engine._league_table('EPL', self.kickoff)['Home']['played'], 6)
        self.assertEqual(self.engine._motivation_multiplier('Away', 'EPL', self.kickoff)[0], 1.015)

    def test_missing_snapshot_never_falls_back_to_cross_season_ranking(self):
        self.path.unlink()
        moves = []
        self.engine._layer_motivation(moves, 1.5, 1.2, 'Home', 'Away', 'EPL', self.kickoff)
        self.assertEqual(moves[0].evidence_state, EVIDENCE_MISSING)
        self.assertEqual((moves[0].home_after, moves[0].away_after), (1.5, 1.2))

    def test_wrong_season_fixture_or_kickoff_is_rejected(self):
        for field, value in [('season', 2025), ('league', 'LaLiga'), ('kickoff', (self.now+timedelta(days=3)).isoformat())]:
            with self.subTest(field=field):
                self.snapshot['fixtures']['fixture'][field] = value
                self.write()
                self.engine._cache.clear()
                self.assertEqual(self.engine._league_table('EPL', self.kickoff), {})
                self.snapshot['fixtures']['fixture'][field] = {'season':2026, 'league':'EPL', 'kickoff':self.kickoff}[field]

    def test_stale_future_and_after_kickoff_snapshots_are_not_historical_evidence(self):
        for stamp in [self.now-timedelta(hours=7), self.now+timedelta(minutes=1), self.now+timedelta(days=3)]:
            with self.subTest(stamp=stamp):
                self.snapshot['leagues']['EPL']['observed_at'] = stamp.isoformat()
                self.write()
                self.engine._cache.clear()
                self.assertEqual(self.engine._league_table('EPL', self.kickoff), {})

    def test_fresh_early_season_table_is_no_signal_not_missing_or_invented_bonus(self):
        for row in self.table.values():
            row['played'] = 5
        self.write()
        moves = []
        self.engine._layer_motivation(moves, 1.5, 1.2, 'Home', 'Away', 'EPL', self.kickoff)
        self.assertEqual(moves[0].evidence_state, EVIDENCE_NO_SIGNAL)
        self.assertEqual((moves[0].home_after, moves[0].away_after), (1.5, 1.2))

    def test_selection_context_reads_same_current_season_table(self):
        for team in ('Home','Away'):
            self.table[team].update(gf=6,ga=3)
        self.write()
        database=Path(self.tmp.name)/'empty.db'
        with sqlite3.connect(database) as conn:
            conn.execute('CREATE TABLE matches(home_team,away_team,home_goals,away_goals,league,status,kickoff)')
        conn.close()
        calculator=EdgeCalculator(context_gate={'enabled':False})
        calculator.standings_path=self.path
        row=dict(match_id='fixture',league='EPL',kickoff=self.kickoff,home_team='Home',away_team='Away')
        with patch('analysis.edge_calculator.DB_PATH',database):
            delta,note=calculator._table_context_adjustment(row,'under')
        self.assertEqual(delta,.025)
        self.assertIn('1.5',note)

    def test_source_parser_ignores_unrelated_text_stats_and_rejects_wrong_season(self):
        entries=[]
        for team,row in self.table.items():
            stats=[dict(name=k,value=v) for k,v in dict(gamesPlayed=6,rank=row['rank'],points=8,pointsFor=6,pointsAgainst=3).items()]
            stats.append(dict(name='note',displayValue='no numeric value'))
            entries.append(dict(team={'displayName':team},stats=stats))
        data={'children':[{'standings':{'season':2026,'entries':entries}}]}
        self.assertEqual(len(parse_standings(data,2026)),20)
        with self.assertRaisesRegex(ValueError,'season'):
            parse_standings(data,2025)

    def test_reviewed_publication_fingerprint_changes_when_standings_change(self):
        database=Path(self.tmp.name)/'fingerprint.db'
        conn=sqlite3.connect(database)
        conn.execute('CREATE TABLE sample(value)')
        conn.commit();conn.close()
        settings={'adjustment_layers':{'standings_file':str(self.path),
            'manual_context_file':str(Path(self.tmp.name)/'context.json')}}
        with patch('scripts.rebuild_card.DB_PATH',database),patch('scripts.rebuild_card.load_settings',return_value=settings):
            before=_input_fingerprint()
            self.snapshot['leagues']['EPL']['table']['Home']['rank']=9
            self.write()
            self.assertNotEqual(before,_input_fingerprint())


if __name__ == '__main__':
    unittest.main()
