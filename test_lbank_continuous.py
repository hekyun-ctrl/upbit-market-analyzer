import unittest
from types import SimpleNamespace
import lbank_follow as follow


def report(d):
    frames={k:dict(status="fresh") for k in ("1m","3m","5m","15m","1h")}
    frames["1m"].update(close=45000,last_close_epoch=120,atr14=80,
                        vwap20=45000-d*20,volume_multiple=1.6)
    frames["15m"].update(swing_high=45500,swing_low=44500)
    trend=dict(ready=True,center_direction=d,timing_direction=d,
               preferred_direction=d,frames={k:dict(score=d*3,ready=True) for k in frames})
    return dict(ready=True,quote=45000,at=124,trend=trend,frames=frames,
                depth=dict(bid=44999,ask=45001),history=dict(support=[],resistance=[]))


class Continuous(unittest.TestCase):
    def setUp(self):
        self.sent=[]
        self.o=SimpleNamespace(last_move={},last_momentum_notice=0,
             save_trend_state=lambda:None,sender=lambda m:self.sent.append(m) or True)

    def test_both_sides_once(self):
        for d in (1,-1):
            self.o.last_move={}
            r=report(d)
            follow.update(self.o,r)
            follow.update(self.o,r)
            msg=self.sent[-1]
            for label in (follow.label(d),"진입가","손절가","목표가","60초","자동주문 없음",
                          "44,900.0" if d==1 else "45,100.0",
                          "45,493.2" if d==1 else "44,506.8"):
                self.assertIn(label,msg)
        self.assertEqual(len(self.sent),2)

    def test_reject(self):
        for patch in (dict(signal_conflict=True),dict(at=160),dict(depth=None),
                      dict(history={}),dict(ready=False),dict(plans=[dict(triggered=True,direction=-1)])):
            follow.update(self.o,dict(report(1),**patch))
        for key,val in (("swing_high",45200),("swing_high",45300)):
            r=report(1)
            r["frames"]["15m"][key]=val
            follow.update(self.o,r)
        self.assertFalse(self.sent)

    def test_failure_does_not_track_as_delivered(self):
        self.o.sender=lambda m:False
        follow.update(self.o,report(-1))
        self.assertNotIn(follow.KEY,self.o.last_move)
