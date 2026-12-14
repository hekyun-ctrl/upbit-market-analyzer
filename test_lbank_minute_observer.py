import unittest
from lbank_minute_observer import analyse, indicators, plan, net, format_notice, ema, CandidateEventGate, format_event, TrendEventGate, format_trend_event


def fixture(period,n,at=1800000000,drift=1):
    end=at//period*period
    rows=[]
    for i in range(n):
        c=59000+i*drift
        rows.append([end-(n-i)*period,c-1,c+5,c-5,c,2,c*2])
    return {"bars":rows,"status":"fresh","consecutive_latest_bars":n,
            "last_close_epoch":end,"source":"test"}


class MinuteObserverTests(unittest.TestCase):
    def test_warmup_and_missing_data(self):
        r=indicators(fixture(300,40))
        self.assertIsNone(r["ema"]["50"])
        self.assertIsNone(r["ema"]["200"])
        self.assertIsNotNone(r["macd"])
        self.assertEqual(r["count"],40)
        self.assertEqual(ema([1,2,3],4),None)
        data=fixture(300,40);data["status"]="stale_or_missing"
        self.assertEqual(indicators(data)["count"],0)

    def test_all_routes_and_no_formal_signal(self):
        snap={"intervals":{k:fixture(p,50) for k,p in
                {"1m":60,"5m":300,"15m":900,"1h":3600,"4h":14400}.items()}}
        r=analyse(snap,59049,{"fundingRate":"0.0001"},None,1800000000)
        self.assertTrue(r["ready"])
        self.assertEqual(set(r["priority"]),set("ABCD"))
        self.assertFalse(r["formal_entry"])
        self.assertFalse(r["orders"])
        self.assertIn("open_interest",r["missing"])
        self.assertTrue(all(not p["formal_entry"] for p in r["plans"]))
        self.assertIn("진입 미확정",format_notice(r))

    def test_gapped_latest_data_blocks(self):
        snap={"intervals":{"1m":fixture(60,4),"5m":fixture(300,50)}}
        r=analyse(snap,59049,{},None,1800000000)
        self.assertFalse(r["ready"])
        self.assertEqual(r["plans"],[])

    def test_cost_and_no_manufactured_target(self):
        bars=fixture(60,50)["bars"]
        p=plan("C",1,60000,60000,bars,bars,True,100)
        self.assertEqual(p["status"],"target_room_unknown")
        self.assertIsNone(p["target1"])
        self.assertLess(net(1,59000,59050),0)

    def test_atr_and_vwap_and_fib(self):
        r=indicators(fixture(60,250))
        self.assertIsNotNone(r["ema"]["200"])
        self.assertEqual(r["atr14"],10)
        self.assertAlmostEqual(r["vwap20"],59000+239.5)
        self.assertLess(r["fib_from_low"]["0.236"],r["fib_from_low"]["0.786"])


    def test_wrong_side_buffered_short_and_long_targets_are_not_published(self):
        for d,entry,barrier in ((-1,59393.8,59391.8),(1,59372.4,59374.4)):
            one=fixture(60,50)["bars"]
            # All recent extrema deliberately sit on the same close barrier.
            five=[[r[0],barrier,barrier,barrier,barrier,1,barrier] for r in one]
            p=plan("B" if d==-1 else "C",d,entry,entry,one,five,True,100)
            self.assertEqual(p["status"],"barrier_too_close")
            self.assertIsNone(p["target1"])
            self.assertIsNone(p["target2"])
            self.assertEqual(p["nearest_barrier"],barrier)

    def test_nearby_unprofitable_target_is_not_displayed(self):
        e=59000
        rows=[[r[0],e+20,e+20,e+20,e+20,1,e+20] for r in fixture(60,50)["bars"]]
        p=plan("C",1,e,e,rows,rows,True,100)
        self.assertEqual(p["status"],"insufficient_room_or_risk")
        self.assertLess(p["net_rr"],0)
        self.assertIsNone(p["target1"])
        r={"at":1800000000,"quote":e,"priority":["C"],"qualified_priority":[],
           "plans":[p],"missing":[]}
        notice=format_notice(r)
        self.assertIn("없음 · 진입 보류",notice)
        self.assertNotIn("가정 진입",notice)
        self.assertIn("순손익비/위험 기준 미충족",notice)

    def test_qualified_geometry_has_ordered_profit_targets(self):
        e=59000
        one=[[r[0],e,e+10,e-10,e,1,e] for r in fixture(60,50)["bars"]]
        for d in (1,-1):
            five=[[r[0],e+d*650,e+d*650,e+d*650,e+d*650,1,e+d*650] for r in one]
            five[-1]=[one[-1][0],e+d*800,e+d*800,e+d*800,e+d*800,1,e+d*800]
            p=plan("C" if d==1 else "B",d,e,e,one,five,True,100)
            self.assertEqual(p["status"],"candidate_observation")
            self.assertGreaterEqual(p["net_rr"],2)
            self.assertGreater(d*(p["target1"]-p["entry"]),0)
            self.assertGreater(d*(p["target2"]-p["target1"]),0)
            self.assertGreater(d*(p["entry"]-p["stop"]),0)
            self.assertFalse(p["formal_entry"])



class CandidateEventGateTests(unittest.TestCase):
    def test_unified_net_rr_boundary(self):
        from lbank_trend_engine import MIN_NET_RR
        from lbank_minute_observer import SWING_MIN_NET_RR
        import os
        expected=1.5 if os.getenv("LBANK_OBSERVER_MIN_NET_RR")=="1.5" else 1.8
        self.assertEqual(MIN_NET_RR, expected)
        self.assertEqual(SWING_MIN_NET_RR, expected)
        for threshold in (1.5,1.8):
            for delta in (-0.01,0,0.01):
                p=self.candidate(); p["net_rr"]=threshold+delta
                self.assertEqual(bool(CandidateEventGate(threshold).evaluate(self.report(0,[p]))),delta>=0)
        for rr, allowed in ((expected-.01, False), (expected, True), (expected+.01, True)):
            p=self.candidate(); p['net_rr']=rr
            self.assertEqual(bool(CandidateEventGate().evaluate(self.report(0,[p]))),allowed)

    def report(self,minute,plans=(),ready=True):
        return {"at":1800000000+minute*60,"quote":59000,"ready":ready,
                "priority":["B","A","C","D"],"plans":list(plans),"missing":[]}

    def candidate(self,d=1,name=None):
        return {"type":name or ("C" if d==1 else "B"),"direction":d,"watch":59000,
                "triggered":True,"status":"candidate_observation","entry":59000,
                "stop":59000-d*100,"target1":59000+d*650,"target2":None,
                "protection_watch":59000+d*120,"net_rr":3.1,"formal_entry":False}

    def test_blocked_and_priority_changes_never_notify(self):
        g=CandidateEventGate()
        for i in range(20):
            p=self.candidate(1 if i%2 else -1)
            p.update(status="insufficient_room_or_risk",net_rr=-.42)
            self.assertEqual(g.evaluate(self.report(i,[p])),[])
        self.assertIsNone(g.active_direction)

    def test_same_direction_duplicate_suppressed_and_opposite_immediate(self):
        g=CandidateEventGate()
        self.assertEqual(len(g.evaluate(self.report(0,[self.candidate()]))),1)
        self.assertEqual(g.evaluate(self.report(1,[self.candidate()])),[])
        self.assertEqual(len(g.evaluate(self.report(2,[self.candidate(-1)]))),1)
        self.assertEqual(g.evaluate(self.report(3,[self.candidate(-1,"A")])),[])

    def test_same_side_rearmed_only_after_three_consecutive_fresh_clear_minutes(self):
        g=CandidateEventGate();g.evaluate(self.report(0,[self.candidate()]))
        for i in (1,2): self.assertEqual(g.evaluate(self.report(i)),[])
        self.assertEqual(g.evaluate(self.report(5)),[])
        self.assertEqual(g.evaluate(self.report(6,[self.candidate()])),[])
        for i in (7,8,9): self.assertEqual(g.evaluate(self.report(i)),[])
        self.assertEqual(len(g.evaluate(self.report(10,[self.candidate()]))),1)

    def test_invalid_geometry_conflicts_and_duplicate_minute(self):
        g=CandidateEventGate()
        p=self.candidate();p["target1"]=58990
        self.assertEqual(g.evaluate(self.report(0,[p])),[])
        self.assertEqual(g.evaluate(self.report(1,[self.candidate(),self.candidate(-1)])),[])
        self.assertEqual(len(g.evaluate(self.report(2,[self.candidate()]))),1)
        self.assertEqual(g.evaluate(self.report(2,[self.candidate(-1)])),[])

    def test_event_format_omits_blocked_routes(self):
        p=self.candidate()
        blocked=self.candidate(-1);blocked["status"]="insufficient_room_or_risk"
        notice=format_event(self.report(0,[p,blocked]),[p])
        self.assertIn("신규 유효 후보",notice)
        self.assertIn("C 롱 관찰",notice)
        self.assertNotIn("B 숏 관찰",notice)
        self.assertIn("순R 3.10",notice)



class TrendEventGateTests(unittest.TestCase):
    def report(self,i,c,atr=60,quote=None):
        return {"at":1800000000+i*60+5,"ready":True,"quote":c if quote is None else quote,
                "regime":"bearish","frames":{"1m":{"status":"fresh","last_close_epoch":1800000000+i*60,"close":c,"atr14":atr}},
                "plans":[{"type":"C","watch":57000},{"type":"B","watch":56800}]}
    def test_new_direction_notice_even_when_no_qualified_plan(self):
        gate=TrendEventGate()
        for i,c in enumerate((59000,58930,58850)):
            self.assertIsNone(gate.evaluate(self.report(i,c)))
        ev=gate.evaluate(self.report(3,58770))
        self.assertEqual(ev["direction"],-1)
        self.assertIn("진입 신호 아님",format_trend_event(self.report(3,58770),ev))
        self.assertIsNone(gate.evaluate(self.report(4,58690)))
        self.assertIsNone(gate.evaluate(self.report(5,58770)))
        self.assertIsNone(gate.evaluate(self.report(6,58850)))
        self.assertEqual(gate.evaluate(self.report(7,58930))["direction"],1)
    def test_fresh_minute_trend_during_five_minute_warmup(self):
        gate = TrendEventGate()
        candidates = CandidateEventGate()
        for i, price in enumerate((59000, 58930, 58850, 58770)):
            report = dict(self.report(i, price), ready=False,
                          reason="fresh_history_insufficient", plans=[])
            event = gate.evaluate(report)
            self.assertEqual(candidates.evaluate(report), [])
        self.assertEqual(event["direction"], -1)

    def test_gap_and_quote_reversal_do_not_emit(self):
        gate=TrendEventGate()
        for i,c in ((0,59000),(1,58900),(3,58700),(4,58600),(5,58500)):
            self.assertIsNone(gate.evaluate(self.report(i,c)))
        self.assertIsNone(gate.evaluate(self.report(6,58400,quote=58700)))
    def test_small_moves_do_not_emit(self):
        gate=TrendEventGate()
        for i in range(20):
            self.assertIsNone(gate.evaluate(self.report(i,59000+i*5)))


if __name__=="__main__":
    unittest.main()
