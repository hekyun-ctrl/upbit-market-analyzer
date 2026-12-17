import unittest
from types import SimpleNamespace
from test_lbank_continuous import report
import lbank_retest_study as study


class TestStudy(unittest.TestCase):
    def setup_plan(self,d=1):
        r=report(d)
        r["trend"].update(structural_direction=d)
        r["frames"]["1m"]["ema"]={"9":45000,"21":45000-d*10}
        r["history"]["pivots"]={"above":[46000],"below":[44000]}
        return r

    def test_isolated(self):
        o=SimpleNamespace(last_move={"direction":1})
        study.observe(o,self.setup_plan())
        self.assertEqual(o.last_move["direction"],1)
        self.assertIn(study.KEY,o.last_move["paper_vwap_1.5"])
        self.assertIsNot(o.last_move["paper_vwap_1.5"],o.last_move["paper_vwap_0.9"])

    def test_samples(self):
        for d in (-1,1):
            r=self.setup_plan(d)
            state={}
            _,s,_=study.step(state,r)
            r.update(at=184,quote=s["e"],depth=dict(bid=s["e"]-1,ask=s["e"]+1))
            self.assertEqual(study.step(state,r)[0],"sample")
            r["at"]=244
            self.assertIsNone(study.step(state,r,bars=[(180,45000,46000,44000)]))
            r["at"]=304
            event,_,net=study.step(state,r,bars=[(240,45000,46000,44000)])
            self.assertEqual(event,"bar_stop")
            self.assertLess(net,0)

    def test_missing(self):
        r=self.setup_plan()
        r["signal_conflict"]=True
        self.assertIsNone(study.candidate(r))
        r["signal_conflict"]=False
        state={}
        study.step(state,r)
        r["at"]+=120
        self.assertEqual(study.step(state,r)[0],"gap")
