import unittest
from math import sin
from types import SimpleNamespace
from test_lbank_continuous import report
import lbank_follow as f
import lbank_priority as p
import lbank_telegram_transport as tg


def example(d,kind="thin"):
    r=report(d)
    r["frames"]["1m"].update(wt=dict(delta=2*d,cross=d,extreme=53),
        swing_high=45025,swing_low=44975)
    r["frames"]["3m"]["ppo"]=dict(delta=.02*d)
    r["trend"]["frames"]["3m"]["score"]=0
    r["history"].update(direction=d,pressure_of_7=5)
    a=45000+80*d
    r["history"]["resistance" if d==1 else "support"]=[[min(a,a+d*50),max(a,a+d*50),1,kind]]
    return r


class TestPriority(unittest.TestCase):
    def test_indicator_math(self):
        rows=[[i,0,101+sin(i),99+sin(i),100+sin(i),1] for i in range(90)]
        self.assertEqual(p.indicators(rows[:30]),{})
        m=p.indicators(rows)
        self.assertAlmostEqual(m["wt"]["slow"],sum(p.indicators(rows[:i])["wt"]["fast"] for i in range(87,91))/4)
        self.assertAlmostEqual(m["ppo"]["hist"],m["ppo"]["line"]-m["ppo"]["signal"])
        scaled=p.indicators([[i,0,h*100,l*100,c*100,v] for i,o,h,l,c,v in rows])
        self.assertAlmostEqual(scaled["ppo"]["line"],m["ppo"]["line"])
        self.assertAlmostEqual(scaled["wt"]["fast"],m["wt"]["fast"])
        self.assertNotIn("wt",p.indicators([[0,0,1,1,1,1]]*80))

    def test_live_route(self):
        for d in (1,-1):
            r=example(d)
            out=[]
            o=SimpleNamespace(last_move={},last_momentum_notice=0,save_trend_state=lambda:None,
                              sender=lambda msg:out.append(msg) or True)
            f.update(o,r)
            self.assertEqual(len(out),1)
            self.assertTrue(tg.eligible_entry(out[0]))
            self.assertEqual(len(tg.brief_entry(out[0]).splitlines()),5)
            self.assertNotIn(f.KEY,o.last_move)
            r["at"]+=60
            r["frames"]["1m"]["last_close_epoch"]+=60
            f.update(o,r)
            self.assertEqual(len(out),1)

    def test_level(self):
        for d in (1,-1):
            for kind in ("contested","uncertain","thin"):
                r=example(d,kind)
                plan,_=f.breakout_setup(r,{},None,ranked=True)
                self.assertEqual(bool(plan),kind=="thin")
                if plan:
                    self.assertEqual(plan["t1"],45000+d*493.2 if d==1 else 44506.7)
                    self.assertEqual(len(r["history"]["resistance" if d==1 else "support"]),1)
            r["frames"]["15m"]["swing_high" if d==1 else "swing_low"]=45000+90*d
            self.assertIsNone(f.breakout_setup(r,{},None,ranked=True)[0])

    def test_pressure_and_guards(self):
        r=example(1)
        one=r["frames"]["1m"]
        one["wt"]["cross"]=0
        self.assertIsNone(f.breakout_setup(r,{},None,ranked=True)[0])
        one["press_high"]=True
        self.assertIsNotNone(f.breakout_setup(r,{},None,ranked=True)[0])
        for mutate in (lambda r:r["history"].update(pressure_of_7=4),
                       lambda r:r.update(signal_conflict=True),
                       lambda r:r["frames"]["1m"].update(volume_multiple=.9),
                       lambda r:r["frames"]["3m"].update(ppo=None),
                       lambda r:r["frames"]["5m"].update(status="stale"),
                       lambda r:r["frames"]["1m"].update(atr14=230),
                       lambda r:r["trend"]["frames"]["15m"].update(score=-3)):
            r=example(1)
            mutate(r)
            self.assertIsNone(f.breakout_setup(r,{},None,ranked=True)[0])
