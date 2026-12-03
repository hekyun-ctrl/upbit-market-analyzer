import unittest
from lbank_minute_observer import analyse, indicators, plan, net, format_notice, ema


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


if __name__=="__main__":
    unittest.main()
