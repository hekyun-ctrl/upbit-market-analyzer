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
