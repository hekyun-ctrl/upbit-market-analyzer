import copy
import unittest
import lbank_follow as follow
import lbank_alert_audit as audit
from test_lbank_frequency import near

class PrebreakDiagnostics(unittest.TestCase):
    def test_geometry_reason(self):
        for d in (-1,1):
            r=near(d)
            q=r["quote"]
            for distance,reason in ((-5,follow.INVALID_TARGET),(0,follow.INVALID_TARGET),(129,"1차 목표까지 130달러 미만")):
                s=dict(d=d,at=r["at"],stop=q-d*100,t1=q+d*distance,t2=None)
                self.assertEqual(follow.assess(copy.deepcopy(r),s),("end",reason))

    def test_diagnostic_no_mutation(self):
        for d in (-1,1):
            r=near(d)
            r["history"]["pivots"]={}
            r["frames"]["1m"]["swing_high" if d==1 else "swing_low"]=45000+d*25
            r["trend"]["frames"]["15m"]["score"]=-d*4
            r["trend"]["frames"]["1h"]["score"]=-d*4
            previous=copy.deepcopy(r)
            result=follow.prebreak_diagnostic(r,d)
            self.assertEqual(r,previous)
            self.assertIn("higher_opposite",result["blocks"])
            self.assertIn("trigger",result)
            self.assertIn("room",result)

    def test_incomplete_stays_unknown(self):
        r=near(1)
        r["frames"]["3m"]["status"]="missing"
        self.assertEqual(follow.prebreak_diagnostic(r,1),{"blocks":["data"]})

    def test_conditional_envelopes(self):
        for d in (-1,1):
            def candle(t,lo,hi):
                prices=sorted((100+d*lo,100+d*hi))
                return (t,100,prices[1],prices[0],100)
            info=dict(evaluated_at=120,side=d,checks={"trigger":110 if d==1 else 90},stop=100+d*0,target=100+d*30)
            # Exact minute boundary checks only the minute starting at 120.
            bars={120:candle(120,1,9),180:candle(180,5,40)}
            self.assertEqual(audit.conditional_outcome(bars,info,240),("untouched","not_applicable"))
            bars[120]=candle(120,1,12)
            self.assertEqual(audit.conditional_outcome(bars,info,240),("possible","target_first"))
            bars[180]=candle(180,-1,40)
            self.assertEqual(audit.conditional_outcome(bars,info,240),("possible","ambiguous"))
            bars[180]=candle(180,-1,20)
            self.assertEqual(audit.conditional_outcome(bars,info,240),("possible","stop_first"))
            bars[120]=candle(120,-1,12)
            self.assertEqual(audit.conditional_outcome(bars,info,240),("possible","unknown_window"))
            self.assertEqual(audit.conditional_outcome({},info,240),("unknown","unknown"))
            self.assertEqual(audit.conditional_outcome(bars,{**info,"evaluated_at":None},240),("unknown","unknown"))

    def test_window_counts_and_no_missing(self):
        rows={i*60:(i*60,45000,45400,44990,45320) for i in range(10)}
        events=[(i*60,dict(state="no_setup",checks={},prebreak_diag={"1":{"blocks":["timing"]}})) for i in range(5)]
        events[3][1].update(state="conditional_sent",side=1,evaluated_at=183,stop=44900,target=45500,checks={"trigger":45550})
        # Invalid conditional geometry must remain unknown.
        events[4][1].update(state="sent",side=-1)
        with self.assertLogs("btc_alert_audit") as log:
            audit.missed_window(rows,events,600)
        self.assertIn("prior_alerts=1",log.output[0])
        self.assertIn("opposite_alerts=1",log.output[0])
        self.assertIn("same:unknown:unknown",log.output[0])
        self.assertIn("'timing': 5",log.output[0])
        with self.assertNoLogs("btc_alert_audit"):
            audit.missed_window(rows,events[1:]+[events[1]],600)

if __name__=="__main__":
    unittest.main()
