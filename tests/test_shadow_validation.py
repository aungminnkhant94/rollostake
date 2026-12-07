import unittest
from datetime import datetime, timedelta, timezone

import numpy as np

from analysis.shadow_validation import ShadowDixonColesModel, chronological_folds
from models.dixon_coles import DixonColesModel, MatchResult


class ShadowValidationTests(unittest.TestCase):
    def setUp(self):
        self.cutoff=datetime(2026,1,10,tzinfo=timezone.utc)
        self.matches=[MatchResult('Home','Away',h,a,'2026-01-01T12:00:00Z','EPL')
                      for h,a in [(0,0),(0,1),(1,0),(1,1),(4,0),(2,3)]]
        self.index={'Home':0,'Away':1}
        self.params=np.array([1.2,.9,1.1,.8,1.35])

    def test_baseline_likelihood_matches_production_including_probability_floor(self):
        baseline=ShadowDixonColesModel(self.cutoff)
        production=DixonColesModel()
        self.assertAlmostEqual(baseline._log_likelihood(self.params,self.matches,self.index),
                               production._log_likelihood(self.params,self.matches,self.index),places=10)
        extreme=np.array([3.,3.,3.,3.,2.])
        self.assertAlmostEqual(baseline._log_likelihood(extreme,self.matches,self.index),
                               production._log_likelihood(extreme,self.matches,self.index),places=10)

    def test_training_never_includes_current_fold_or_unavailable_result(self):
        too_recent=MatchResult('Home','Away',1,0,(self.cutoff-timedelta(minutes=60)).isoformat(),'EPL')
        held_out=MatchResult('Home','Away',3,0,(self.cutoff+timedelta(days=1)).isoformat(),'EPL')
        folds=list(chronological_folds(self.matches+[too_recent,held_out],self.cutoff,self.cutoff+timedelta(days=2)))
        cutoff,train,test=folds[0]
        self.assertEqual(cutoff,self.cutoff)
        self.assertNotIn(too_recent,train)
        self.assertNotIn(held_out,train)
        self.assertEqual(test,[held_out])
        with self.assertRaisesRegex(ValueError,'unavailable'):
            ShadowDixonColesModel(self.cutoff).fit(self.matches+[too_recent])

    def test_research_options_are_explicit_and_do_not_change_production(self):
        research=ShadowDixonColesModel(self.cutoff,half_life_days=180,ridge=2)
        research.defense_prior=1.15
        baseline=ShadowDixonColesModel(self.cutoff)
        self.assertNotEqual(research._log_likelihood(self.params,self.matches,self.index),
                            baseline._log_likelihood(self.params,self.matches,self.index))
        self.assertFalse(hasattr(DixonColesModel(),'ridge'))


if __name__=='__main__':unittest.main()
