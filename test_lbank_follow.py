import unittest
from types import SimpleNamespace
from unittest.mock import Mock
import lbank_follow as f

class FollowTest(unittest.TestCase):
    def setUp(self):
        self.o=SimpleNamespace(last_move={"direction":1},last_momentum_notice=1800000005,sender=Mock(return_value=True),save_trend_state=Mock())
        self.frames={k:dict(status="fresh",last_close_epoch=1800000000,close=47000,atr14=60,vwap20=46980,swing_high=47400,swing_low=46600,volume_multiple=1.5) for k in ("1m","3m","5m","15m","1h")}
        self.r=dict(at=1800000005,quote=47000,frames=self.frames,depth=dict(bid=46999.9,ask=47000.1),ready=True,trend=dict(center_direction=1,frames={k:dict(ready=True,score=3) for k in self.frames}))
    def tick(self):
        self.r["at"]+=60
        for v in self.frames.values():v["last_close_epoch"]+=60
        f.update(self.o,self.r)
    def test_long_once(self):
        f.update(self.o,self.r)
        self.assertFalse(self.o.sender.called)
        self.tick();self.tick();self.tick()
        self.o.sender.assert_called_once()
        msg=self.o.sender.call_args.args[0]
        for tag in ("진입 조건 충족","손절","목표","순손익비","60초"):self.assertIn(tag,msg)
    def test_short(self):
        self.frames["1m"]["vwap20"]=47020
        self.r["trend"]["center_direction"]=-1
        for a in self.r["trend"]["frames"].values():a["score"]=-3
        self.assertEqual(f.assess(self.r,f.start(self.r,-1))[0],"pass")
    def test_no_chase(self):
        f.update(self.o,self.r)
        self.r["quote"]=47100
        self.tick();self.tick()
        self.o.sender.assert_called_once()
        self.assertIn("300달러 미만",self.o.sender.call_args.args[0])
    def test_cost_and_range(self):
        s=f.start(self.r,1)
        s["stop"]=46800
        self.assertIn("손익비",f.assess(self.r,s)[1])
        s.update(stop=46900,t1=47305)
        self.assertEqual(f.assess(self.r,s)[0],"wait")
    def test_no_repeat(self):
        self.r["ready"]=False
        f.update(self.o,self.r)
        self.tick();self.tick()
        self.assertFalse(self.o.sender.called)
        self.r["ready"]=True
        self.tick()
        self.o.sender.assert_called_once()
    def test_stop(self):
        f.update(self.o,self.r)
        self.r["quote"]=46880
        self.tick()
        self.assertIn("무효",self.o.sender.call_args.args[0])
