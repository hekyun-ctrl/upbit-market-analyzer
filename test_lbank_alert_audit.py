import unittest
import lbank_alert_audit as audit
import lbank_follow as f
from test_lbank_frequency import near


class AlertReview(unittest.TestCase):
    def test_touch_and_expiry(self):
        for d in (-1,1):
            for high,low,result in ((109,91,"untouched"),(112,88,"possible")):
                prev=dict(at=125,d=d,trigger=100+d*10,level=100+d*8)
                state={"break_notice":prev}
                bars=[(120,100,high,low),(180,100,105,95)]
                self.assertFalse(audit.observe(state,dict(last_close_epoch=180),bars))
                self.assertTrue(audit.observe(state,dict(last_close_epoch=240),bars))
                self.assertEqual(prev["outcome"],result)
                self.assertTrue(audit.cooldown(prev,310,d,prev["level"],10))
                self.assertTrue(audit.cooldown(prev,300,d,200,10))
                self.assertEqual(audit.cooldown(prev,310,d,200,10),result!="untouched")
                renewal=audit.notice(prev,310,dict(d=d,level=200,trigger=201))
                renewal["outcome"]="untouched"
                self.assertTrue(audit.cooldown(renewal,520,d,300,10))

    def test_gap(self):
        prev=dict(at=125,d=1,trigger=110,level=108)
        audit.observe({"break_notice":prev},dict(last_close_epoch=240),[(180,100,103,99)])
        self.assertEqual(prev["outcome"],"gap")
        self.assertTrue(audit.cooldown(prev,310,1,200,10))

    def test_conditional_zone(self):
        for d in (-1,1):
            r=near(d)
            key="resistance" if d==1 else "support"
            r["history"][key]=[[45030,45055,2,"contested"]] if d==1 else [[44945,44970,2,"contested"]]
            plan,_=f.breakout_setup(r,{},None)
            self.assertGreater(d*(plan["trigger"]-45000),55)
            r["history"][key][0][1 if d==1 else 0]=45000+d*100
            self.assertIsNone(f.breakout_setup(r,{},None)[0])

    def test_fade_requires_break(self):
        r=near(1)
        p=dict(triggered=True,direction=-1,type="A",status="insufficient_room_or_risk",watch=45045)
        r["plans"]=[p]
        self.assertIsNone(f.continuous_setup(r)[0])
        self.assertGreater(f.breakout_setup(r,{},None)[0]["trigger"],45045)
        p["status"]="candidate_observation"
        self.assertIsNone(f.breakout_setup(r,{},None)[0])
        p.update(type="B",status="insufficient_room_or_risk")
        self.assertIsNone(f.breakout_setup(r,{},None)[0])

    def test_missed_window(self):
        events=[(i*60,dict(state="no_setup",checks={})) for i in range(5)]
        rows={i*60:(i*60,45000,45400,44990,45320) for i in range(5,10)}
        with self.assertLogs("btc_alert_audit") as log:
            audit.missed_window(rows,events,600)
        self.assertIn("prior_alerts=0",log.output[0])
        rows.pop(360)
        with self.assertNoLogs("btc_alert_audit"):
            audit.missed_window(rows,events,600)

    def test_stacked_swing(self):
        for d in (1,-1):
            r=near(d)
            key="swing_high" if d==1 else "swing_low"
            r["frames"]["15m"][key]=45000+55*d
            r["history"]["pivots"]={"above" if d==1 else "below":[45000+450*d]}
            plan,_=f.breakout_setup(r,{},None)
            self.assertGreater(d*(plan["trigger"]-45000),55)
            self.assertGreater(d*(plan["t1"]-plan["trigger"]),200)
            r["frames"]["15m"][key]=45000+120*d
            self.assertIsNone(f.breakout_setup(r,{},None)[0])

    def test_unseeded_only_strong_future_break(self):
        from test_lbank_transition import fixture
        for d in (1,-1):
            r=fixture(d)
            t=r["trend"]
            t.update(structural_direction=0,timing_direction=0,preferred_direction=0,
                     guard_reason=None,center_guard_reason=None,phase="undetermined")
            plan,_=f.breakout_setup(r,{},None,transition=True)
            self.assertGreater(d*(plan["trigger"]-r["quote"]),0)
            self.assertEqual(t["timing_direction"],0)
            for k,v in [("guard_reason","quote_structure_breach"),("macro_reference_direction",-d),
                        ("phase","invalidated"),("opposite_evidence",1)]:
                self.assertIsNone(f.breakout_setup(dict(r,trend={**t,k:v}),{},None,transition=True)[0])
            r["frames"]["1m"]["volume_multiple"]=1
            self.assertIsNone(f.breakout_setup(r,{},None,transition=True)[0])
