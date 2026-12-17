import io
import json
import tempfile
import unittest
from pathlib import Path
from lbank_zb.funding_history import fetch_history, FundingHistoryThread
from lbank_zb.delivery import Dispatcher
from lbank_zb.core import Costs, D, dumps
from lbank_zb.live import LiveEngine
from lbank_zb.journal import EventStore

class FundingHistoryTest(unittest.TestCase):
    def fixture(self, rows, total=None):
        def opener(req, timeout):
            q=json.loads(req.data)
            p=q['pageIndex']
            return io.BytesIO(json.dumps({'code':200,'data':{
                'symbol':q['symbol'],'startTimeMs':q['startTimeMs'],'endTimeMs':q['endTimeMs'],
                'pageIndex':p,'total':len(rows) if total is None else total,
                'list':rows[(p-1)*100:p*100]}}).encode())
        return opener
    def rows(self,n):
        return [{'symbol':'BTCUSDT','id':str(i),'capitalRate':'0.0001','fdRtTime':str((1000+i)*1000)} for i in range(n)]
    def test_pagination_without_mark_price_claim(self):
        archive=fetch_history(900,2000,self.fixture(self.rows(101)),lambda:2100)
        self.assertEqual(archive['rate_count'],101)
        self.assertTrue(archive['pagination_complete'])
        self.assertFalse(archive['verified_funding_pnl'])
        self.assertIsNone(archive['records'][0]['mark_price'])
    def test_duplicate_and_missing_page_fail_closed(self):
        rows=self.rows(101)
        rows[100]=rows[0]
        with self.assertRaises(ValueError):
            fetch_history(900,2000,self.fixture(rows),lambda:2100)
        with self.assertRaises(ValueError):
            fetch_history(900,2000,self.fixture(self.rows(1),total=2),lambda:2100)
    def test_empty_and_wrong_symbol_rejected(self):
        with self.assertRaises(ValueError):
            fetch_history(900,2000,self.fixture([]),lambda:2100)
        rows=self.rows(1);rows[0]['symbol']='ETHUSDT'
        with self.assertRaises(ValueError):
            fetch_history(900,2000,self.fixture(rows),lambda:2100)
    def test_archive_persisted_not_qualified(self):
        a=fetch_history(900,2000,self.fixture(self.rows(1)),lambda:2100)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'rates.json'
            worker=FundingHistoryThread(path,lambda s,e:a)
            result=worker.collect(4000000)
            self.assertEqual(result['rate_count'],1)
            self.assertFalse(result['verified_funding_pnl'])
            self.assertEqual(json.loads(path.read_text())['records'],a['records'])

class DeliveryReadinessTest(unittest.TestCase):
    def test_due_ready_not_starved_and_ack_not_device_delivery(self):
        s=EventStore(':memory:',LiveEngine(Costs(None,None,D(2),None,None,None,None)))
        self.addCleanup(s.close)
        event={'kind':'READY','time':100,'quote_received':100,'message':'test only','expires':220}
        with s.db:
            s.db.execute("INSERT INTO outbox(key,kind,payload,expires,status) VALUES(?,?,?,?,?)",
                         ('deferred','READY',dumps(event),220,'FAILED'))
            s.db.execute("INSERT INTO delivery_meta VALUES(?,?,?)",('deferred',200,100))
            s.db.execute("INSERT INTO outbox(key,kind,payload,expires,status) VALUES(?,?,?,?,?)",
                         ('fresh','READY',dumps(event),220,'PENDING'))
        messages=[]
        w=Dispatcher(s,lambda m: messages.append(m) or True,enabled=True)
        self.assertEqual(w.drain(100,limit=1),1)
        self.assertEqual(len(messages),1)
        self.assertEqual(s.db.execute("SELECT status FROM outbox WHERE key='fresh'").fetchone()[0],'ACK')
        self.assertEqual(s.db.execute("SELECT status FROM outbox WHERE key='deferred'").fetchone()[0],'FAILED')
    def test_urgent_due_before_ready(self):
        s=EventStore(':memory:',LiveEngine(Costs(None,None,D(2),None,None,None,None)))
        self.addCleanup(s.close)
        with s.db:
            for key,kind in [('ready','READY'),('risk','HARD_STOP')]:
                event={'kind':kind,'time':100,'quote_received':100,'message':'test','expires':220,'id':'fixture'}
                s.db.execute("INSERT INTO outbox(key,kind,payload,expires,status) VALUES(?,?,?,?,?)",
                             (key,kind,dumps(event),220,'PENDING'))
        self.assertEqual(Dispatcher(s,lambda m:True,enabled=True).drain(100,limit=1),1)
        self.assertEqual(s.db.execute("SELECT status FROM outbox WHERE key='risk'").fetchone()[0],'ACK')
