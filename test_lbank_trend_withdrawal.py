"""Observer withdrawal lifecycle regressions, no live transport."""
import unittest
from lbank_minute_observer import candidate_withdrawal

class WithdrawalTests(unittest.TestCase):
    def setUp(self):
        self.candidate={"direction":1,"stop":47050,"episode":42}
        self.report={"quote":47100,"trend":{"ready":True,"preferred_direction":1,"episode":42}}

    def test_no_unsent_candidate_warning(self):
        self.assertIsNone(candidate_withdrawal({},None))

    def test_valid_candidate_stays(self):
        self.assertIsNone(candidate_withdrawal(self.report,self.candidate))

    def test_price_breach(self):
        self.report["quote"]=47050
        self.assertEqual(candidate_withdrawal(self.report,self.candidate),"candidate_stop_breached")

    def test_direction_conflict(self):
        self.report["trend"].update(preferred_direction=0,guard_reason="opposing_closed_frames")
        self.assertEqual(candidate_withdrawal(self.report,self.candidate),"opposing_closed_frames")

    def test_episode_change(self):
        self.report["trend"]["episode"]=43
        self.assertEqual(candidate_withdrawal(self.report,self.candidate),"trend_direction_changed")

    def test_missing_data(self):
        self.report["trend"]={}
        self.assertEqual(candidate_withdrawal(self.report,self.candidate),"trend_data_unavailable")

    def test_nearest_barrier_blocks(self):
        self.report["blocked_swing_plan"]={"status":"blocked_by_nearest_barrier"}
        self.assertEqual(candidate_withdrawal(self.report,self.candidate),"nearest_barrier_rr_insufficient")
