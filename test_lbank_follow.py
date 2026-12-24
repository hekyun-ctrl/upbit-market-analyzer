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
        self.o.sender.assert_called_once()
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
        self.r["ready"]=False
        f.update(self.o,self.r)
        self.r["quote"]=47270
        self.tick();self.tick()
        self.o.sender.assert_not_called()
        self.assertNotIn(f.KEY,self.o.last_move)
    def test_cost_and_range(self):
        s=f.start(self.r,1)
        s["stop"]=46800
        self.assertIn("손익비",f.assess(self.r,s)[1])
        s.update(stop=46900,t1=47255)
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

    def test_unannounced_stop(self):
        self.r["ready"]=False
        f.update(self.o,self.r)
        self.r["quote"]=46880
        self.tick()
        self.o.sender.assert_not_called()

    def test_silent_timeout(self):
        self.r["ready"]=False
        f.update(self.o,self.r)
        for _ in range(16):self.tick()
        self.o.sender.assert_not_called()

    def test_failed_send_has_no_followup(self):
        self.o.sender.return_value=False
        f.update(self.o,self.r)
        self.r["quote"]=47400
        self.tick()
        self.o.sender.assert_called_once()

    def test_target_once(self):
        f.update(self.o,self.r)
        self.r["quote"]=47400
        self.tick();self.tick()
        self.assertEqual(self.o.sender.call_count,2)
        self.assertIn("1차 목표",self.o.sender.call_args.args[0])

    def test_reversal(self):
        f.update(self.o,self.r)
        self.r["trend"].update(center_direction=-1,timing_direction=-1)
        self.tick();self.tick()
        self.assertEqual(self.o.sender.call_count,2)
        self.assertIn("추세 반전",self.o.sender.call_args.args[0])

    def test_conflict(self):
        self.r["signal_conflict"]=True
        f.update(self.o,self.r)
        self.o.sender.assert_not_called()

    def test_reference_not_required(self):
        for rr, expected in [(1.49999,'below'), (1.5,'flex'), (1.79999,'flex'),
                             (1.8,'standard'), (float('nan'),'below')]:
            self.assertEqual(f.rr_band(rr),expected)

    def test_flex_delivery_both_sides(self):
        for d in (1,-1):
            self.setUp()
            self.o.last_move['direction']=d
            self.r['trend']['center_direction']=d
            for v in self.r['trend']['frames'].values():v['score']=3*d
            self.frames['1m']['vwap20']=47000-60*d
            f.update(self.o,self.r)
            self.o.sender.assert_called_once()
            self.assertIn('1.8 미만',self.o.sender.call_args.args[0])
            self.tick()
            self.o.sender.assert_called_once()

    def test_flex_never_uses_second_target_or_bypasses_trend(self):
        self.frames['1m']['vwap20']=46940
        s=f.start(self.r,1)
        s.update(t1=47320,t2=49000)
        self.assertIn('손익비',f.assess(self.r,s)[1])
        self.r['trend']['frames']['3m']['score']=-1
        f.update(self.o,self.r)
        self.o.sender.assert_not_called()

    def test_target_after_execution_buffer(self):
        for d in (1,-1):
            self.setUp()
            self.r['trend']['center_direction']=d
            for v in self.r['trend']['frames'].values(): v['score']=3*d
            self.frames['1m'].update(vwap20=47000-5*d,atr14=30)
            s=f.start(self.r,d)
            # At 200 net distance this wider stop still fails the RR check.
            s['t1']=round(47000+d*204.6,1)
            self.assertIn("손익비",f.assess(self.r,s)[1])
            self.frames['1m'].update(atr14=10,vwap20=47000-2*d)
            s=f.start(self.r,d)
            for distance,stage in [(129.9,'end'),(130,'wait'),(131.5,'wait'),(131.6,'wait'),(199.9,'pass'),(200,'pass'),(201.5,'pass'),(201.6,'pass'),(249.9,'pass'),(250,'pass'),(270,'pass')]:
                s['t1']=round(47000+d*distance,1)
                self.assertEqual(f.assess(self.r,s)[0],stage,(d,distance))

