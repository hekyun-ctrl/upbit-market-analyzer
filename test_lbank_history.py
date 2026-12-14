import unittest
from unittest.mock import patch
import lbank_history as h


class History(unittest.TestCase):
    def setUp(self):
        self.rows=[[1700000000+i*3600,100,150,50,100,2,200] for i in range(2160)]

    def test_conservation(self):
        for days in (7,30,90):
            p=h.profile(self.rows,days,3600)
            self.assertEqual(sum(p['bins'].values()),days*48)
        self.assertIsNone(h.profile(self.rows[:-1],90,3600))
        self.rows[100][0]+=1
        self.assertIsNone(h.profile(self.rows,90,3600))

    def test_empty_volume(self):
        for row in self.rows: row[5]=0
        self.assertIsNone(h.profile(self.rows,7,3600))

    def test_nodes(self):
        for i in range(168):
            j=[1,2,3,4,5][i%5]
            self.rows[-1-i][2:4]=[j*50+10,j*50]
            self.rows[-1-i][5]=[0,2,12,.1,11,1][j]
        p=h.profile(self.rows,7,3600)
        self.assertEqual(p["poc"],2)
        self.assertIn(3,p["nodes"]["LVN"])
        self.assertIn(4,p["nodes"]["HVN"])

    def test_extensions(self):
        self.assertIsNone(h.extension(self.rows,10))
        self.rows[-1][4]=45
        self.assertEqual(h.extension(self.rows,10)["atr"],[40,30])
        self.rows[-1][4]=151
        self.assertEqual(h.extension(self.rows,10)["fib"],[177.2,211.8])

    def test_partial(self):
        r=dict(timestamp=1700000000000,open=10,close=11,high=11,low=9)
        self.assertFalse(h.normalize([r],3600,1700003599))
        with self.assertRaises(ValueError):h.normalize([r,dict(r,low=1)],3600,1700003600)

    def test_pagination(self):
        def page(cat,tf,n,until):
            return [dict(timestamp=r[0]*1000,open=100,close=100,high=150,low=50) for r in self.rows if not until or r[0]<until][-n:]
        with patch.object(h,"page",page),patch.object(h.time,"sleep"):
            self.assertEqual(len(h.collect("linear","1h",2160,self.rows[-1][0]+3600)),2160)

    def test_partial_page_keeps_tail(self):
        r=dict(timestamp=1700000000000,open=10,close=11,high=11,low=9)
        with patch.object(h,"page",side_effect=[[r],[]]),patch.object(h.time,"sleep"):
            self.assertEqual(len(h.collect("linear","4h",550,1700014400)),1)

    def test_history_without_minute(self):
        data=dict(status="fresh",consecutive_latest_bars=100,bars=self.rows[-100:])
        with patch.object(h,"CACHE",{}):
            v=h.assess(dict(at=1700000000,quote=100,frames={k:dict(atr14=10) for k in ("5m","15m")}),dict(intervals={"5m":data,"15m":data}))
        self.assertEqual(v["pressure_of_7"],0)
