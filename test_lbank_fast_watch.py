import unittest
from types import SimpleNamespace
from unittest.mock import Mock
import lbank_fast_watch as f

class Early(unittest.TestCase):
    def setUp(self):
        self.one=dict(status='fresh',last_close_epoch=1800000000,close=47000,atr14=70,ema={21:46980},vwap20=46970,rsi={7:56},macd={'hist':2})
        self.big=dict(status='fresh',last_close_epoch=1800000000,swing_high=47200,swing_low=46500)
        self.r=dict(at=1800000005,quote=47000,frames={'1m':self.one,'15m':self.big})
        self.prev=(1799999940,46900)
    def test_distance(self):
        self.big["swing_high"]=47130
        self.assertEqual(f.detect(self.r,self.prev)[0],1)
        self.r['quote']+=1
        self.assertIsNone(f.detect(self.r,self.prev))
    def test_short(self):
        self.one.update(close=46800,rsi={7:40},macd={'hist':-4})
        self.r['quote']=46800
        self.assertEqual(f.detect(self.r,(1799999940,47000))[0],-1)
    def test_age(self):
        self.assertIsNone(f.detect(self.r,(1799999880,46900)))
        self.r['at']+=40
        self.assertIsNone(f.detect(self.r,self.prev))
    def test_once(self):
        ob=SimpleNamespace(last_move={},sender=Mock(return_value=True),save_trend_state=Mock(),last_momentum_notice=0)
        rows=[[1799999880,0,0,0,46900],[1799999940,0,0,0,47000]]
        self.assertTrue(f.watch(ob,self.r,rows))
        self.assertFalse(f.watch(ob,self.r,rows))
        self.assertEqual(ob.sender.call_count,1)

