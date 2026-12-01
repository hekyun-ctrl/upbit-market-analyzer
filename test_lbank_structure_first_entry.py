import unittest
from lbank_structure_first_entry import structural_targets, rr_tier, incident_guard, confirmation_age, POLICY

class StructureFirstEntryTests(unittest.TestCase):
    def test_no_observed_target_not_fabricated(self):
        self.assertIsNone(structural_targets(1,60971,[],115.712,400))
    def test_known_barrier_both_directions(self):
        a=structural_targets(1,60790.8,[60899.3,61100],115.6,350)
        self.assertIsNotNone(a)
        self.assertLess(a[0],a[1])
        self.assertEqual(a[1],60899.3)
        b=structural_targets(-1,60971,[60850,60500],115.6,350)
        self.assertGreater(b[0],b[1])
        self.assertEqual(b[1],60850)
    def test_target_not_beyond_observed_range(self):
        self.assertIsNone(structural_targets(1,60971,[61535.5],115.7,300))
    def test_incident_99_recorded_evidence(self):
        ok,reason=incident_guard(dict(target_room="unknown",extension_atr=1.742586601973576,
                dominant_intact=False,fresh_completed_minute=False,strategy="breakout",rr1=1.50))
        self.assertFalse(ok)
        self.assertEqual(reason,"unverified_target_room")
    def test_freshness_and_extension(self):
        x=dict(target_room="clear",extension_atr=1.0,dominant_intact=False,
               fresh_completed_minute=False,strategy="breakout",rr1=1.6)
        self.assertFalse(incident_guard(x)[0])
        self.assertTrue(incident_guard(dict(x,fresh_completed_minute=True))[0])
        self.assertFalse(incident_guard(dict(x,extension_atr=1.74,fresh_completed_minute=True))[0])
    def test_flexible_not_fixed_two(self):
        self.assertEqual(rr_tier(1.3),"research_only")
        self.assertEqual(rr_tier(1.5),"flexible")
        self.assertEqual(rr_tier(2.1),"standard")
        self.assertTrue(incident_guard(dict(target_room="clear",extension_atr=1.0,
                  dominant_intact=True,strategy="trend_retest",rr1=1.6))[0])
    def test_age(self):
        self.assertEqual(confirmation_age(True,{"structural_target_policy":POLICY}),15)
        self.assertEqual(confirmation_age(False,{"structural_target_policy":POLICY}),30)
        self.assertEqual(confirmation_age(True,{}),30)

class StructureFirstMonitorIntegrationTests(unittest.TestCase):
    def test_realistic_target_and_risk_caps_or_unknown_room(self):
        from unittest.mock import patch
        import lbank_futures_monitor as m
        from test_lbank_entry_geometry import state
        from test_lbank_entry_refinement import complete_minutes
        for d in (1,-1):
            s=complete_minutes(state())
            key="high" if d==1 else "low"
            s["five_bars"][10][key]=80000+d*400
            # Isolate the target/fee logic from validity of the synthetic timestamps.
            with patch.multiple(m, ENTRY_REFINEMENT_MODE="capture", STRUCTURE_FIRST_ENABLED=True), \
                 patch.object(m,"native_entry_geometry",return_value={"stop_floor_fraction":.0005,"atr5":80.}), \
                 patch.object(m,"ranked_entry_evidence",side_effect=lambda *args,**kwargs: dict(
                    ready=True,location_ok=True,extension_atr=.7,atr5=80.,max_extension_atr=2.5,
                    atr_target_exception=False,may_override_single_pivots=False,overrides=[])):
                plan=m.calculate_plan(s["prices"],d,dict(strategy="breakout"),native_state=s)
                self.assertIsNotNone(plan)
                self.assertEqual(plan["target2"],80000+d*400)
                self.assertGreaterEqual(plan["rr1"],1.5)
                self.assertLess(plan["rr1"],2.)
                self.assertLessEqual(plan["net_loss"],m.REF_BALANCE*m.RISK_FRACTION)
                self.assertLessEqual(plan["margin"],m.REF_BALANCE*m.MAX_MARGIN_FRACTION)
                s["five_bars"][10][key]=80000+d*10
                self.assertIsNone(m.calculate_plan(s["prices"],d,dict(strategy="breakout"),native_state=s))
