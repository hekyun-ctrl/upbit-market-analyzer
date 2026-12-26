import unittest
from lbank_rsi_forward import RsiForwardAudit
from lbank_native_entry import SOURCE
from lbank_integrated_shadow import net

def bar(s,o,h,l,c):
    return dict(start=s,open=o,high=h,low=l,close=c,quality="stream_closed")

def evidence(direction=1):
    return dict(rsi_veto_counterfactual=dict(approval=False, risk_plan_available=True,
        direction=direction, strategy="breakout", stage="watch", bar=540,
        risk_plan=dict(price=60000.,stop=60000.-direction*100,target1=60000.+direction*400)))

class RsiForwardTests(unittest.TestCase):
    def test_dedup_and_ambiguous(self):
        audit=RsiForwardAudit()
        self.assertEqual(len(audit.record(evidence(),610)),1)
        self.assertEqual(audit.record(evidence(),625),[])
        self.assertEqual(audit.record(evidence(),670),[])
        rows=[bar(600,60000,60500,59800,60000)]
        self.assertEqual(audit.observe(dict(source=SOURCE,minute_bars=rows),660),[])
        rows.append(bar(660,60000,60420,59890,60000))
        out=audit.observe(dict(source=SOURCE,minute_bars=rows),720)
        self.assertEqual(out[0]["outcome"],"ambiguous_both")
        self.assertIsNone(out[0]["net_r"])
        self.assertFalse(out[0]["approval"])
        self.assertFalse(out[0]["funding_verified"])

    def test_adverse_gap_and_target_both_directions(self):
        for d in (-1,1):
            audit=RsiForwardAudit()
            audit.record(evidence(d),610)
            op=60000-d*120
            b=bar(660,op,op+5,op-5,op)
            result=audit.observe(dict(source=SOURCE,minute_bars=[b]),720)[0]
            self.assertEqual(result["outcome"],"stop")
            self.assertLess(result["net_r"],-1)
            audit=RsiForwardAudit()
            audit.record(evidence(d),610)
            b=bar(660,60000,max(60000,60000+d*410),min(60000,60000+d*410),60000+d*400)
            result=audit.observe(dict(source=SOURCE,minute_bars=[b]),720)[0]
            self.assertEqual(result["outcome"],"target")
            self.assertGreater(result["net_r"],0)

    def test_no_missing_bar_or_funding_claim(self):
        audit=RsiForwardAudit()
        audit.record(evidence(),610)
        result=audit.observe(None,660+1800+120)
        self.assertEqual(result[0]["outcome"],"incomplete")
        self.assertIsNone(result[0]["net_r"])
        self.assertFalse(result[0]["performance_claim"])

    def test_timeout_charges_slippage(self):
        audit=RsiForwardAudit()
        audit.record(evidence(),610)
        rows=[bar(s,60000,60005,59995,60000) for s in range(660,2460,60)]
        result=audit.observe(dict(source=SOURCE,minute_bars=rows),2460)[0]
        self.assertEqual(result["outcome"],"timeout")
        self.assertAlmostEqual(result["net_per_btc"],net(1,60000,60000,True))
        self.assertFalse(result["execution_verified"])

if __name__=="__main__":
    unittest.main()
