import unittest
from types import SimpleNamespace
from test_lbank_transition import fixture
import lbank_quiet as quiet
import lbank_follow as f
import lbank_telegram_transport as tg


def case(d,compression=False):
    r=fixture(d)
    one=r["frames"]["1m"]
    r["frames"]["5m"]["macd"]={"hist":d}
    ratios=[1.2,1.3,1.1,.6,.45,.22] if compression else [.8,.9,.6,.7,1.3,.22]
    close=[44990,44985,44995,44988,44990,45000] if compression else [44990,44985,44995,44960,44970,45000]
    one.update(volume_multiple=.22,volume_window=[[45000+d*(c-45000),v,45000-20*d] for c,v in zip(close,ratios)])
    one["press_high" if d==1 else "press_low"]=compression
    return r


class TestQuiet(unittest.TestCase):
    def test_both(self):
        for d in (-1,1):
            for compression in (True,False):
                r=case(d,compression)
                plan,_=f.breakout_setup(r,{},None,transition=True)
                self.assertEqual(plan["priority"]["quiet"],"compression" if compression else "pullback")
                self.assertTrue(plan["trigger"])
                sent=[]
                o=SimpleNamespace(last_move={},last_momentum_notice=0,save_trend_state=lambda:None,
                                  sender=lambda m:sent.append(m) or True)
                f.update(o,r)
                self.assertEqual(len(sent),1)
                self.assertNotIn(f.KEY,o.last_move)
                self.assertTrue(tg.eligible_entry(sent[0]))
                self.assertIn("조건부",tg.brief_entry(sent[0]))
                self.assertEqual(f.assess(r,f.start(r,d),early=True)[0],"wait")

    def test_veto(self):
        for change in (lambda r:r["frames"]["1m"].update(volume_window=[]),
                       lambda r:r["frames"]["3m"].update(macd={"hist":-1}),
                       lambda r:r["history"].update(pressure_of_7=5),
                       lambda r:r["frames"]["1m"]["volume_window"][-2].__setitem__(1,.5),
                       lambda r:r["history"].update(resistance=[[45100,45150,2,"contested"]]),
                       lambda r:r["frames"]["1m"].update(atr14=230)):
            r=case(1)
            change(r)
            self.assertIsNone(f.breakout_setup(r,{},None,transition=True)[0])

    def test_denominator(self):
        rows=[[i*60,1,1,1,1,10,10] for i in range(26)]
        self.assertFalse(quiet.window(rows[:-1]))
        rows[-1][5]=rows[-1][6]=2
        self.assertEqual(quiet.window(rows)[-1],[1,.2,1])
        rows[-1][5]=0
        self.assertFalse(quiet.window(rows))
