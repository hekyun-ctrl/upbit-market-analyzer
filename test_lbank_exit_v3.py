import unittest
import lbank_follow as f


class ExitV3(unittest.TestCase):
    def test_target(self):
        for d in (1,-1):
            r={"frames":{"1m":{"atr14":72.66,"volume_multiple":4},"5m":{"macd":{"hist":d,"delta":d}}},"history":{"direction":d,"pressure_of_7":7}}
            w=50395.3
            stop=w-d*93.6
            t=f.first_exit(r,d,w,stop,w+397.1*d)
            if d==1:self.assertEqual(t,50724.9)
            self.assertLess(d*(t-w),397)
            self.assertGreaterEqual((d*(t-w)-.0007*w-.0008*t)/(93.6+.0007*w+.0008*stop),1.5)
            self.assertEqual(f.first_exit(r,d,w,stop,w+d*180),w+d*180)

    def test_retry(self):
        prev=dict(outcome="untouched",at=60,d=1,trigger=112,level=110)
        r=dict(at=305,quote=108,frames={"1m":dict(last_close_epoch=300,close=108,
            volume_window=[[103+i,1,90+i] for i in range(6)])})
        self.assertTrue(f.retry_allowed(prev,r,1,110,10))
        for change in [dict(renewed=True),dict(outcome="possible"),dict(outcome="gap"),dict(at=240),dict(d=-1)]:
            self.assertFalse(f.retry_allowed({**prev,**change},r,1,110,10))

    def test_protection(self):
        for status in ("untouched","possible"):
            state=dict(break_notice=dict(at=1,outcome=status),exit_study_v3=dict(at=1,d=1,worst=500,stop=450,target=700))
            with self.assertLogs("btc_follow",level="INFO") as logs:
                f.LOG.info("test")
                f.protection_study(state,dict(last_close_epoch=180),[[120,500,710,420]])
            self.assertNotIn("exit_study_v3",state)
            self.assertEqual("ambiguous" in str(logs.output),status=="possible")
