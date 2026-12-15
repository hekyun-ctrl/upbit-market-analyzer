import unittest
from unittest.mock import Mock
from types import SimpleNamespace
import lbank_follow as f


class EarlyTurnTest(unittest.TestCase):
    def setup_case(self,d=1):
        now=1800000005
        frames={k:dict(status="fresh",last_close_epoch=now-5,close=47000,
                    atr14=60,vwap20=47000-20*d,swing_high=47500,swing_low=46500,
                    volume_multiple=1.5,macd={"hist":d}) for k in ("1m","3m","5m","15m","1h")}
        self.o=SimpleNamespace(last_move={},last_momentum_notice=0,sender=Mock(return_value=True),
                               save_trend_state=Mock())
        self.r=dict(at=now,quote=47000,frames=frames,depth=dict(bid=46999.9,ask=47000.1),
            ready=True,history=dict(support=[],resistance=[]),
            trend=dict(center_direction=-d,timing_direction=d,guard_reason="countertrend_not_confirmed",
                       frames={k:dict(ready=True,score=d*sc) for k,sc in zip(frames,[4,4,4,-1,-4])}),
            plans=[dict(type="C" if d==1 else "B",triggered=True,direction=d,
                        watch=47000-15*d,stop=47000-90*d,nearest_barrier=47000+450*d)])

    def test_early_and_follow(self):
        for d in [1,-1]:
            self.setup_case(d)
            self.assertEqual(f.assess(self.r,f.start(self.r,d))[0],"wait")
            f.update(self.o,self.r)
            self.o.sender.assert_called_once()
            self.assertIn('단기 전환',self.o.sender.call_args.args[0])
            self.assertIn('손절',self.o.sender.call_args.args[0])
            f.update(self.o,self.r)
            self.o.sender.assert_called_once()
            self.r.update(at=self.r['at']+60,quote=47000-110*d)
            f.update(self.o,self.r)
            self.assertIn('손절 기준 도달',self.o.sender.call_args.args[0])

    def test_blocks(self):
        for change in [
            lambda r:r.update(signal_conflict=True),
            lambda r:r["frames"]["1m"].update(last_close_epoch=1),
            lambda r:r["frames"]["1m"].update(volume_multiple=.1),
            lambda r:r["trend"]["frames"]["1h"].update(ready=False),
            lambda r:r["trend"]["frames"]["15m"].update(score=-3),
            lambda r:r["trend"].update(guard_reason="unrecognized"),
            lambda r:r["frames"]["15m"].update(macd={"hist":-1}),
            lambda r:r["plans"][0].update(nearest_barrier=47100),
            lambda r:r["plans"][0].update(stop=46740),
            lambda r:r["plans"][0].update(stop=46600),
            lambda r:r["history"].update(resistance=[[47010,47020,1,'uncertain']]),
            lambda r:r.update(depth={}),
            lambda r:r.update(quote=46980)]:
            self.setup_case()
            change(self.r)
            f.update(self.o,self.r)
            self.o.sender.assert_not_called()
            self.assertNotIn(f.KEY,self.o.last_move)

    def test_failed_send(self):
        self.setup_case()
        self.o.sender.return_value=False
        f.update(self.o,self.r)
        self.o.sender.assert_called_once()
        self.assertNotIn(f.KEY,self.o.last_move)
