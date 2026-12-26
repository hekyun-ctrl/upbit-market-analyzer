import unittest,tempfile
from types import SimpleNamespace
import lbank_follow as f
import lbank_pressure as p
from test_lbank_continuous import report
from lbank_telegram_transport import eligible_entry


def example():
    rows=[]
    for hi,close in [(45280,45220),(45210,45180),(45170,45150),(45100,45080)]:
        for c in [45020,close,close,45040,45000]:
            rows.append([60*len(rows),c,hi,44990,c,1])
    return rows


class Pressure(unittest.TestCase):
    def test_observed_rolling_ranges(self):
        windows=[(44700,44838),(44695.1,44790.8),(44715.9,44793.8),(44682.1,44769.8)]
        closes=[44771.3,44754.8,44788.5,44797.6,44790.7,44774.1,44769,44759.7,
                44736.9,44716,44753.3,44773.6,44785.4,44758.2,44751.6,44761.6,
                44722.6,44728.1,44699.9,44712.9]
        x=p.shape(windows,closes,41.755)
        self.assertEqual(x["level"],44695.1)
        self.assertEqual(x["rebounds"],[102.5,90.3,66.5])
        for i,value in ((3,(44682,44850)),(0,(44750,44838)),(3,(44682,44798))):
            changed=windows.copy()
            changed[i]=value
            self.assertIsNone(p.shape(changed,closes,41.755))
        closes[15]=44793
        self.assertIsNone(p.shape(windows,closes,41.755))

    def test_break_and_gap(self):
        rows=example()
        one=dict(status="fresh",close=45000,last_close_epoch=1200,atr14=80)
        self.assertEqual(p.detect(rows,one)["phase"],"compression")
        rows.append([1200,45000,45010,44900,44920,2])
        one.update(last_close_epoch=1260,close=44920)
        self.assertEqual(p.detect(rows,one)["phase"],"first_break")
        rows[4][0]+=60
        self.assertIsNone(p.detect(rows,one))

    def test_blockers(self):
        r=report(-1)
        setup=dict(phase="compression",edge=44950,level=45000,ceiling=45100)
        self.assertTrue(p.qualify(r,setup,f)[0])
        for patch in (dict(depth={}),dict(signal_conflict=True),dict(at=160),
                      dict(history={"support":[[44800,44900,1,"thin"]],"resistance":[]})):
            self.assertIsNone(p.qualify(dict(r,**patch),setup,f)[0])
        r["frames"]["1m"]["volume_multiple"]=.15
        self.assertIsNone(p.qualify(r,setup,f)[0])

    def test_delivery_once(self):
        with tempfile.TemporaryDirectory() as path:
            sent=[]
            o=SimpleNamespace(path=path+"/btc",last_move={},last_momentum_notice=0,
                save_trend_state=lambda:None,sender=lambda m:sent.append(m) or True)
            r=report(-1)
            r["trend"].update(center_direction=0,guard_reason="center_unconfirmed")
            rows=[[60*i,45000,45050,44990,45000,1] for i in range(20)]
            rows.extend([[b[0]+1200]+b[1:] for b in example()])
            r["frames"]["1m"]["last_close_epoch"]=2400
            r["at"]=2404
            f.update(o,r,rows)
            self.assertEqual(len(sent),1)
            self.assertTrue(eligible_entry(sent[0]))
            self.assertIn("조건부 진입 · 지지 압축",sent[0])
            o.last_move.pop(f.KEY)
            o.last_move.pop("follow_sent_minute")
            f.update(o,r,rows)
            self.assertEqual(len(sent),1)
