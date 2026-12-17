import json,sqlite3,tempfile,unittest
from contextlib import closing
from types import SimpleNamespace
from test_lbank_continuous import report
import lbank_decision as v
import lbank_follow as f

class Decision(unittest.TestCase):
    def test_paired(self):
        bars=[(60*i,100,101,99,100,2) for i in range(61)]
        data=dict(t=0,state="end",bias=-1,side=-1,stop=None,target=None,paper=0)
        with tempfile.TemporaryDirectory() as d:
            path=d+"/db"
            v.save(path,data,[])
            for i in range(2):
                v.save(path,dict(data,t=3660),bars)
            with closing(sqlite3.connect(path)) as db:
                result=dict(db.execute("SELECT n,data FROM outcomes_v2"))
                self.assertEqual(len(list(db.execute("SELECT * FROM outcomes_v2"))),4)
                self.assertEqual(sorted(result),list(v.WINDOWS))
                self.assertLess(json.loads(result[60])["bias"]["net"],0)
    def test_uncertain(self):
        self.assertEqual(v.outcome({},0,1,1,90,110)["status"],"gap")
        self.assertEqual(v.outcome({60:(60,100,111,89,99)},0,1,1,90,110)["status"],"ambiguous")
    def test_no_paper_send(self):
        r=report(-1)
        r["trend"]["guard_reason"]="center_unconfirmed"
        review=dict(side=0,decision="no_setup")
        with self.assertLogs("btc_decision") as cap:
            f.update(SimpleNamespace(last_move={},last_momentum_notice=0,save_trend_state=lambda:None,
                                     sender=lambda m:self.fail(m)),r)
        self.assertIn('"paper":-1',cap.output[0])
    def test_new_target(self):
        for conflict,old_target in ((False,45020),(True,45020),(False,44980)):
            r=report(-1)
            r["signal_conflict"]=conflict
            old=dict(f.start(r,-1),t1=old_target)
            sent=[]
            f.update(SimpleNamespace(last_move={f.KEY:old},last_momentum_notice=0,
                     save_trend_state=lambda:None,sender=lambda m:sent.append(m) or True),r)
            self.assertEqual(len(sent),int(not conflict and old_target>45000))
    def test_indicators(self):
        x=v.extra([(i,1,i+3,i+1,i+2,1) for i in range(21)],list(range(21)))
        self.assertEqual(x,dict(mfi14=100,obv_change20=20,stoch_rsi14=100))
