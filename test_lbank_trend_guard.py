"""Regression tests for direction conflict and misleading extension R."""
import unittest
from unittest.mock import patch
from lbank_trend_guard import guard_trend, macro_reference
from lbank_trend_engine import evaluate_trend, conditional_plan


def state(scores=(3,3,3,-1,-4), close=47100, invalid=47050, d=1):
    frames={k:{"ready":True,"score":s} for k,s in zip(
        ("1m","3m","5m","15m","1h"),scores)}
    frames["1m"]["close"]=close
    frames["4h"]={"ready":False,"score":None}
    frames["5m"]["last_start"]=900
    return dict(ready=True,stamp=1200,frames=frames,macro_ready=False,
                macro_direction=None,direction=0,forming_direction=d,
                preferred_direction=d,phase="reversal_forming",
                invalidation=invalid,episode=900,opposite_evidence=0)


class GuardTests(unittest.TestCase):
    def test_real_1106_invalidated_long(self):
        # 2026-12-11 11:06:07 KST, observed report, not a fill.
        r=guard_trend(state((-4,-5,-1,-1,-4),47009),47000.1)
        self.assertEqual(r["preferred_direction"],0)
        self.assertEqual(r["phase"],"invalidated")
        self.assertEqual(r["guard_reason"],"sealed_minute_structure_breach")
        self.assertEqual(r["structural_state"]["preferred_direction"],0)
        self.assertEqual(r["short_term_direction"],-1)

    def test_real_1050_all_negative_no_long(self):
        r=guard_trend(state((-5,-2,-1,-2,-4),47111.5),47111.5)
        self.assertEqual(r["preferred_direction"],0)
        self.assertEqual(r["macro_reference_direction"],-1)

    def test_quote_only_breach_suspends_not_flips(self):
        s=state((4,4,4,3,4),47100)
        r=guard_trend(s,47049.9)
        self.assertEqual(r["preferred_direction"],0)
        self.assertEqual(r["structural_direction"],1)
        self.assertEqual(r["guard_reason"],"quote_structure_breach")
        self.assertEqual(guard_trend(s,47101)["preferred_direction"],1)

    def test_single_minute_indicator_not_direction_flip(self):
        r=guard_trend(state((-5,3,4,4,4)),47100)
        self.assertEqual(r["preferred_direction"],1)

    def test_strong_countertrend_can_be_observed(self):
        r=guard_trend(state((4,4,4,3,-4)),47100)
        self.assertEqual(r["preferred_direction"],1)
        self.assertEqual(r["macro_reference_direction"],-1)
        self.assertFalse(r["macro_ready"])

    def test_symmetric_short_invalidation(self):
        r=guard_trend(state((4,5,1,1,4),47100,47050,-1),47105)
        self.assertEqual(r["preferred_direction"],0)
        self.assertEqual(r["structural_state"]["preferred_direction"],0)
        self.assertEqual(r["short_term_direction"],1)

    def test_invalidated_state_cannot_rearm_same_five_minute(self):
        s=state((-4,-5,-1,-1,-4),47009)
        frames=s["frames"]
        with patch("lbank_trend_engine.rows_for",side_effect=lambda snap,k:k), \
             patch("lbank_trend_engine.frame_evidence",side_effect=lambda k:frames[k]):
            first=evaluate_trend({},s,quote=47000.1)
            self.assertEqual(first["preferred_direction"],0)
            frames["1m"]={"ready":True,"score":5,"close":47150}
            second=evaluate_trend({},first,quote=47150)
            self.assertEqual(second["preferred_direction"],0)
            self.assertEqual(second["phase"],"invalidated")

    def test_full_macro_and_conflicting_partial(self):
        f=state()["frames"]
        self.assertEqual(macro_reference(f,False,None),-1)
        self.assertEqual(macro_reference(f,True,1),1)
        f["4h"]={"ready":True,"score":4}
        self.assertIsNone(macro_reference(f,False,None))


class BarrierTests(unittest.TestCase):
    def plan(self,levels):
        one=[[i*60,9980,9982,9970,9980,1,9980] for i in range(5)]
        one[-1]=[240,9980,10001,9970,10000,1,10000]
        five=[[i*300,9980,10001,9970,10000,1,10000] for i in range(5)]
        trend=state((4,4,4,3,4))
        trend["frames"]["5m"]["reclaim_up"]=True
        report={"ready":True,"quote":10000,"depth":{"ask":10000},
                "frames":{"1m":{"atr14":5},"5m":{"atr14":20}}}
        net=lambda d,e,x,stop=False:d*(x-e)-10
        with patch("lbank_trend_engine.rows_for",side_effect=lambda snap,k:one if k=="1m" else five), \
             patch("lbank_trend_engine.target_levels",return_value=levels):
            return conditional_plan(report,{},trend,net)

    def test_far_target_cannot_override_near_barrier(self):
        r=self.plan([(10010,"5m_pivot"),(10200,"15m_pivot")])
        self.assertEqual(r["status"],"blocked_by_nearest_barrier")
        self.assertLess(r["nearest_net_rr"],1.8)
        self.assertGreater(r["extension_net_rr"],1.8)
        self.assertFalse(r["formal_entry"])

    def test_clear_room_remains_conditional_not_entry(self):
        r=self.plan([(10200,"15m_pivot")])
        self.assertEqual(r["status"],"conditional_swing_observation")
        self.assertGreaterEqual(r["nearest_net_rr"],1.8)
        self.assertFalse(r["formal_entry"])
