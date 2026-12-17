import unittest
import lbank_hist_flow as hf
from lbank_trend_engine import frame_evidence
from test_lbank_continuous import report
import lbank_follow as f


class TestZone(unittest.TestCase):
    def test_mixed(self):
        for pair in [(0,3),(2,0),(-2,3),(3,-2),(None,3),(float("nan"),2)]:
            self.assertEqual(hf.zone(*pair),0)

    def test_context_and_timing(self):
        for d in (-1,1):
            m=dict(line=d*46.1,signal=d*57.1,hist=-11*d)
            self.assertEqual(hf.zone(m["line"],m["signal"]),d)
            self.assertEqual(hf.timing_vote(m),0)
            m.update(hf.flow([-18*d,-14*d,-11*d]))
            self.assertEqual(hf.timing_vote(m),d)

    def test_trend_correction(self):
        for d in (-1,1):
            rows=[]
            for i in range(100):
                c=45000+d*(10*i-max(i-96,0)*20)
                rows.append([i*60,c,c+1,c-1,c,1,c])
            t=frame_evidence(rows)
            self.assertLess(d*t["macd_hist"],0)
            self.assertEqual(t["votes"]["macd"],d)
            self.assertEqual(len(t["votes"]),5)

    def test_adverse(self):
        for d in (-1,1):
            r=report(d)
            for k in ("5m","15m"):
                r["frames"][k]["macd"]=dict(zone=d,hist=-2*d,delta=-d)
            s=f.start(r,d)
            self.assertEqual(f.assess(r,s)[0],"wait")
            r["frames"]["5m"]["macd"]["delta"]=d
            self.assertEqual(f.assess(r,s)[0],"pass")
