import unittest
import lbank_follow as follow
from test_lbank_sequence_turn import fixture, observer, step


class ExtensionTest(unittest.TestCase):
    def test_observed_late_breaks(self):
        for trigger, ref, atr in [(49904.3,49314.27,135.14),(49957,49598.70,86.51)]:
            self.assertEqual(follow.extension_guard(dict(vwap20=ref,atr14=atr),
                             dict(trigger=trigger,d=1)), "extended_break")

    def test_boundary_and_invalid(self):
        for d in (-1,1):
            plan=dict(trigger=45000+150*d,d=d)
            one=dict(vwap20=45000,atr14=50)
            self.assertEqual(follow.extension_guard(one,plan),"extended_break")
            plan["trigger"]-=d*.1
            self.assertIsNone(follow.extension_guard(one,plan))
            self.assertEqual(follow.extension_guard({},plan),"extension_data")
            self.assertIsNone(follow.extension_guard(one,dict(d=d)))

    def test_no_send_or_cooldown(self):
        for d in (-1,1):
            r=fixture(d)
            r["frames"]["1m"]["vwap20"]=45000-160*d
            messages=[]
            o=observer(d,messages)
            result=step(o,r)
            self.assertEqual(result["checks"]["extension"],"extended_break")
            self.assertFalse(messages)
            self.assertNotIn("seq_sent",o.last_move)

    def test_volume_shadow_only(self):
        r=fixture(1)
        for v in r["trend"]["frames"].values():v["score"]=4
        r["trend"].update(center_direction=1,guard_reason=None)
        r["frames"]["1m"].update(volume_multiple=1.1,volume_window=[
            [44970,1.6,44930],[44980,1.5,44940],[45000,1.1,44950]])
        checks={}
        self.assertEqual(follow.sequence_setup(r,{},None,1,checks=checks),(None,"volume"))
        self.assertIn("volume_shadow",checks)
