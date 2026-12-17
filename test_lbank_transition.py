import unittest
from types import SimpleNamespace
from test_lbank_continuous import report
import lbank_follow as f
import lbank_telegram_transport as tg


def fixture(d):
    r=report(d)
    r["at"]=3604
    r["frames"]["1m"].update(swing_high=45025,swing_low=44975,last_close_epoch=3600)
    for k in ("1m","3m"):
        r["frames"][k]["macd"]={"hist":d}
    t=r["trend"]
    t.update(structural_direction=d,center_direction=0,guard_reason="center_unconfirmed",
             center_guard_reason="center_unconfirmed")
    r["history"].update(pivots={},direction=d,pressure_of_7=6)
    return r


class TestTransition(unittest.TestCase):
    def test_actual_delivery_path(self):
        for d in (-1,1):
            r=fixture(d)
            msgs=[]
            old=dict(d=-d,phase="pass",ack=True,passed=2900,stop=45000+d*500,t1=45000-d*400)
            o=SimpleNamespace(last_move={f.KEY:old,"direction":d},last_momentum_notice=r["at"],
                              sender=lambda msg:msgs.append(msg) or True,save_trend_state=lambda:None)
            side="resistance" if d==1 else "support"
            r["history"][side]=[[45080,45110,1,"thin"]] if d==1 else [[44890,44920,1,"thin"]]
            f.update(o,r)
            self.assertEqual(len(msgs),1)
            self.assertTrue(tg.eligible_entry(msgs[0]))
            self.assertIn("조건부",tg.brief_entry(msgs[0]))
            self.assertNotIn(f.KEY,o.last_move)
            self.assertIn("follow_audit_2900",o.last_move)
            self.assertEqual(len(r["history"][side]),1)
            r["at"]+=60
            r["frames"]["1m"]["last_close_epoch"]+=60
            f.update(o,r)
            self.assertEqual(len(msgs),1)

    def test_hard_guards(self):
        for mutate in (lambda r:r["trend"].update(guard_reason="opposing_closed_frames"),
                       lambda r:r["trend"].update(macro_direction=-1),
                       lambda r:r["frames"]["1h"].update(status="stale"),
                       lambda r:r["frames"]["1m"].update(volume_multiple=.2),
                       lambda r:r.update(signal_conflict=True),
                       lambda r:r["history"].update(resistance=[[45080,45100,2,"contested"]]),
                       lambda r:r["history"].update(resistance=[[45080,45100,1,"uncertain"]]),
                       lambda r:r["frames"]["1m"].update(atr14=240),
                       lambda r:r["frames"]["3m"].update(macd={"hist":1,"div":-1})):
            r=fixture(1)
            mutate(r)
            self.assertIsNone(f.breakout_setup(r,{},None,transition=True)[0])

    def test_barrier_clearance(self):
        r=fixture(1)
        r["history"]["resistance"]=[[45020,45050,2,"contested"],[45100,45150,1,"thin"]]
        plan,_=f.breakout_setup(r,{},None,transition=True)
        self.assertGreater(plan["trigger"],45050)
        r["history"]["pivots"]["above"]=[45125]
        self.assertIsNone(f.breakout_setup(r,{},None,transition=True)[0])

    def test_countertrend_requires_extra_evidence(self):
        r=fixture(-1)
        r["trend"].update(center_direction=1,guard_reason="center_countertrend",center_guard_reason="center_countertrend")
        self.assertIsNotNone(f.breakout_setup(r,{},None,transition=True)[0])
        r["history"]["pressure_of_7"]=5
        self.assertIsNone(f.breakout_setup(r,{},None,transition=True)[0])
