"""Offline tests for the BTC sequence path. No credentials or network."""
import unittest
from types import SimpleNamespace
import lbank_follow as follow
import lbank_telegram_transport as transport


def fixture(d):
    keys = ("1m", "3m", "5m", "15m", "1h", "4h")
    frames = {k: dict(status="fresh", swing_low=44600, swing_high=45400,
                      macd=dict(hist=2*d, delta=d, div=0, sustained=0))
              for k in keys}
    frames["1m"].update(last_close_epoch=1200, close=45000, atr14=50,
                        volume_multiple=2, vwap20=45000-50*d,
                        swing_low=44990, swing_high=45010)
    frames["5m"]["macd"].update(hist=-2*d, sustained=d)
    trend = dict(ready=True, center_direction=-d, guard_reason="countertrend_not_confirmed",
                 frames={k: dict(ready=True, score=n*d)
                         for k,n in zip(keys, (4, -1, -3, -2, -5, 1))})
    history = dict(support=[], resistance=[], pivots={})
    # Initial plan has insufficient room. Conditional trigger must clear
    # the entire zone and compute risk to the next real obstacle.
    history["resistance" if d==1 else "support"] = [
        [45015,45025,2,"contested"] if d==1 else [44975,44985,2,"contested"]]
    return dict(at=1205, ready=True, quote=45000, frames=frames, trend=trend,
                depth=dict(bid=44999,ask=45001), history=history)


def observer(d, messages, ack=True):
    return SimpleNamespace(last_momentum_notice=1205, save_trend_state=lambda:None,
        last_move=dict(direction=d,seq_quotes=[[1200-i*60,45000-d*i*25] for i in (3,2,1)]),
        sender=lambda message: messages.append(message) or ack)


def step(o,r):
    review=dict(ctx=None,checks={},decision="no_setup",side=0)
    follow._evaluate(o,r,[],review)
    return review


class SequenceTurn(unittest.TestCase):
    def test_retry_both_directions(self):
        for d in (1,-1):
            messages=[]
            o=observer(d,messages)
            r=fixture(d)
            result=step(o,r)
            self.assertEqual(result["decision"],"conditional_sent",result)
            checks=result["checks"]
            self.assertLess(checks["sequence_retry_room"],200)
            self.assertEqual(checks["sequence_route"],"closed_turn")
            self.assertGreater(d*(checks["trigger"]-45000),25)
            self.assertGreater(d*(result["target"]-checks["trigger"]),200)
            self.assertTrue(transport.eligible_entry(messages[0]))
            brief=transport.entry_text(messages[0])
            self.assertIn("상위 추세 미확인",brief)
            self.assertIn("미도달 시 무효",brief)
            self.assertEqual(o.last_move["seq_sent"],1200)
            step(o,r)
            self.assertEqual(len(messages),1)

    def test_no_ack_is_not_sent(self):
        o=observer(1,[],False)
        self.assertEqual(step(o,fixture(1))["decision"],"delivery_failed")
        self.assertNotIn("seq_sent",o.last_move)

    def test_gap_opposite_and_cooldown(self):
        for d in (1,-1):
            for mode in ("gap","opposite","cooldown","invalidated"):
                with self.subTest(d=d,mode=mode):
                    r=fixture(d)
                    messages=[]
                    o=observer(d,messages)
                    if mode=="gap":
                        o.last_move["seq_quotes"].pop()
                    if mode=="opposite":
                        o.last_move["direction"]=-d
                    if mode=="cooldown":
                        o.last_move["seq_sent"]=900
                    if mode=="invalidated":
                        o.last_move[follow.KEY]=dict(d=d,phase="wait",at=1190,
                            stop=45000+d*10,t1=45000+d*350)
                    self.assertNotIn("sequence",step(o,r)["checks"])
                    self.assertFalse(messages)

    def test_protections(self):
        for d in (1,-1):
            for name,change in (
                ("duplicate",lambda r:r["frames"]["1m"].update(last_close_epoch=1140)),
                ("stale",lambda r:r.update(at=1240)),
                ("book",lambda r:r.update(depth={})),
                ("conflict",lambda r:r.update(signal_conflict=True)),
                ("hard",lambda r:r["trend"].update(guard_reason="sealed_minute_structure_breach")),
                ("center",lambda r:r["trend"]["frames"]["15m"].update(score=-5*d)),
                ("macro",lambda r:r["trend"].update(macro_direction=-d)),
                ("four",lambda r:r["trend"]["frames"]["4h"].update(score=-d)),
                ("weak",lambda r:r["frames"]["1m"].update(volume_multiple=0.9)),
                ("hist",lambda r:r["frames"]["3m"]["macd"].update(hist=-d)),
                ("missing",lambda r:r["frames"]["1h"].pop("macd")),
                ("slow",lambda r:r["frames"]["5m"]["macd"].update(sustained=0)),
                ("div",lambda r:r["frames"]["3m"]["macd"].update(div=-d)),
                ("room",lambda r:r["frames"]["5m"].update(swing_high=45100,swing_low=44900)),
                ("rr",lambda r:r["frames"]["5m"].update(swing_high=45250,swing_low=44750)),
            ):
                with self.subTest(d=d,name=name):
                    r=fixture(d)
                    change(r)
                    messages=[]
                    result=step(observer(d,messages),r)
                    self.assertFalse(messages,result)
                    if name=="rr":
                        self.assertIn("손익비",result["checks"]["sequence"])

    def test_normal_route(self):
        r=fixture(1)
        r["trend"]["frames"]["1h"]["score"]=3
        r["frames"]["1h"].pop("macd")
        messages=[]
        result=step(observer(1,messages),r)
        self.assertEqual(result["checks"]["sequence_route"],"aligned")
        self.assertTrue(transport.eligible_entry(messages[0]))
        self.assertNotIn("상위 추세 미확인",messages[0])


if __name__=="__main__":
    unittest.main()
