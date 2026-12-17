import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
import lbank_move_alert as m

class Alerts(unittest.TestCase):
    def setUp(self):
        self.r=dict(ready=True,at=12002,quote=1000,frames={k:dict(status="fresh",close=1000,
          atr14=2,last_close_epoch=12000,volume_multiple=1.5) for k in ("1m","3m","5m","15m")},
          trend=dict(preferred_direction=1,center_direction=1,frames={k:dict(score=3,ready=True)
          for k in ("1m","3m","5m","15m","1h")}),depth=dict(ask=1000),
          plans=[dict(direction=1,type="C",watch=999,triggered=True,status="candidate_observation",stop=995,target1=1012)])
        self.o=SimpleNamespace(active_notice=None,last_move={},last_momentum_notice=0,sender=Mock(return_value=True),save_trend_state=Mock())
    def test_costs(self):
        self.assertEqual(m.assess(self.r,1.5)[1],"qualified")
        self.assertIsNone(m.assess(self.r,1.8)[0])
        self.r["plans"][0]["target1"]=1011
        self.assertIsNone(m.assess(self.r,1.5)[0])
    def test_stale(self):
        self.r["at"]+=60
        self.assertIsNone(m.assess(self.r,1.5)[0])
    def test_lost(self):
        self.r["quote"]=998
        self.assertIsNone(m.assess(self.r,1.5)[0])
    def test_risk(self):
        self.r["trend"]["center_direction"]=-1
        self.assertEqual(m.assess(self.r,1.5)[0]["kind"],"risk")
    @patch.object(m,"push",return_value="off")
    def test_once(self,_):
        for i in range(2): m.dispatch(self.o,self.r,1.5,"test")
        self.o.sender.assert_called_once()
    @patch.object(m,"push",return_value="ok")
    def test_backup(self,_):
        self.assertTrue(m.deliver(lambda _:False,"test"))
    def test_short(self):
        self.r["plans"][0].update(direction=-1,type="B",watch=1001,stop=1005,target1=987)
        self.r["depth"]=dict(bid=1000)
        self.r["trend"].update(center_direction=-1,preferred_direction=-1)
        for f in self.r["trend"]["frames"].values(): f["score"]=-3
        self.assertEqual(m.assess(self.r,1.5)[1],"qualified")
    def test_early_reversal_is_risk_only(self):
        for k,n in zip(("1m","3m","5m","15m"),(5,-2,-4,-5)):
            self.r["trend"]["frames"][k]["score"]=n
        self.r["plans"][0]["watch"]=997
        self.assertEqual(m.assess(self.r,1.5)[0]["kind"],"risk")
        self.r["frames"]["1m"]["volume_multiple"]=0.6
        self.assertIsNone(m.assess(self.r,1.5)[0])
    def test_volume_only(self):
        self.r["frames"]["1m"]["volume_multiple"]=2.5
        self.r["plans"][0]["status"]="insufficient_room_or_risk"
        ev,reason=m.assess(self.r,1.5)
        self.assertEqual(reason,"volume_break")
        self.assertIn("진입 조건 미확정",m.render(ev,1000,"test"))
