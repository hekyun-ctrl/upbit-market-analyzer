import unittest
from types import SimpleNamespace
from test_lbank_continuous import report
import lbank_follow as f
import lbank_telegram_transport as tg

def near(d):
    r=report(d)
    r["frames"]["5m"]["swing_high" if d==1 else "swing_low"]=45000+d*25
    return r

class Frequency(unittest.TestCase):
    def monitor(self):
        self.sent=[]
        return SimpleNamespace(last_move={},last_momentum_notice=0,save_trend_state=lambda:None,
                               sender=lambda m:self.sent.append(m) or True)

    def test_conditional(self):
        for d in (1,-1):
            o=self.monitor()
            r=near(d)
            f.update(o,r)
            self.assertEqual(len(self.sent),1)
            self.assertTrue(tg.eligible_entry(self.sent[0]))
            brief=tg.brief_entry(self.sent[0])
            self.assertEqual(len(brief.splitlines()),5)
            self.assertIn("돌파 시" if d==1 else "이탈 시",brief)
            self.assertNotIn(f.KEY,o.last_move)
            r["at"]+=60
            r["frames"]["1m"]["last_close_epoch"]+=60
            self.assertEqual(f.breakout_setup(r,o.last_move,None)[1],"cooldown")
            f.update(o,r)
            self.assertEqual(len(self.sent),1)

    def test_guards(self):
        for mutate in (lambda r:r.pop("depth"),lambda r:r.update(signal_conflict=True),
                       lambda r:r["frames"]["1m"].update(vwap20=45020),
                       lambda r:r["frames"]["5m"].update(status="stale"),
                       lambda r:r["frames"]["15m"].update(swing_high=45150),
                       lambda r:r["trend"].update(timing_direction=-1)):
            r=near(1)
            mutate(r)
            self.assertIsNone(f.breakout_setup(r,{},None)[0])

    def test_tracking(self):
        o=self.monitor()
        r=report(1)
        o.last_move[f.KEY]=dict(d=1,phase='pass',ack=True,passed=r["at"]-601,stop=44800,t1=45750,t2=None)
        f.update(o,r)
        self.assertEqual(len(self.sent),1)
        key=next(k for k in o.last_move if k.startswith("follow_audit_"))
        r.update(quote=45751,at=184)
        f.update(o,r)
        self.assertNotIn(key,o.last_move)
