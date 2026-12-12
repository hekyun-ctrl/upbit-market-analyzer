import sqlite3
import tempfile
import unittest
from pathlib import Path
from lbank_market_read import snapshot,read_bars,make_handler

class MarketReadTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"native.sqlite3"
        self.db=sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE native_bars(period INTEGER,start INTEGER,open REAL,high REAL,low REAL,close REAL,volume REAL,turnover REAL,quality TEXT)")
    def add(self,p,start,quality="stream_closed"):
        self.db.execute("INSERT INTO native_bars VALUES(?,?,?,?,?,?,?,?,?)",(p,start,100,103,99,102,2,200,quality))
        self.db.commit()
    def test_native_gap_and_forming(self):
        self.add(60,60)
        self.add(60,180)
        self.add(60,240,"forming")
        r=read_bars(self.db,60,316,5)
        self.assertEqual(r["status"],"stale_or_missing")
        self.assertEqual(r["consecutive_latest_bars"],0)
        self.assertEqual(r["bar_count"],2)
        self.assertEqual(r["bars"][-1][0],180)
    def test_exact_aggregation_and_missing_bucket(self):
        for s in (0,300,600,900,1500):
            self.add(300,s)
        r=read_bars(self.db,900,1800,2)
        self.assertEqual(r["bars"],[[0,100.,103.,99.,102.,6.,600.]])
        self.assertEqual(r["consecutive_latest_bars"],0)
        self.add(300,1200)
        r=read_bars(self.db,900,1800,2)
        self.assertEqual(r["consecutive_latest_bars"],2)
        self.assertEqual(r["status"],"fresh")
    def test_snapshot_read_only_and_bound(self):
        for s in range(0,300*5,60):
            self.add(60,s)
        r=snapshot(self.path,["1m"],now=1500,compact=True)["intervals"]["1m"]
        self.assertEqual(len(r["bars"]),3)
        self.assertEqual(r["consecutive_latest_bars"],25)
        self.assertEqual(r["source"],"lbank_native_stream_1m")
        with self.assertRaises(ValueError):
            read_bars(self.db,60,1500,251)
    def test_missing_db_not_created(self):
        p=self.path.with_name("missing.sqlite")
        with self.assertRaises(sqlite3.Error):
            snapshot(p,["1m"],now=1500)
        self.assertFalse(p.exists())

    def test_http_root_alias_query_and_trailing_slash(self):
        import json
        import threading
        import urllib.request
        import urllib.error
        from http.server import HTTPServer
        server=HTTPServer(("127.0.0.1",0),make_handler(self.path))
        worker=threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            base="http://127.0.0.1:"+str(server.server_port)
            for suffix in ("/","/market/btcusdt","/market/btcusdt/","/market/BTCUSDT?pretty=1"):
                with urllib.request.urlopen(base+suffix,timeout=3) as response:
                    body=json.load(response)
                    self.assertEqual(body["symbol"],"BTCUSDT")
                    self.assertEqual(set(body["intervals"]),{"1m","5m","15m","1h","4h"})
            with urllib.request.urlopen(base+"/market/btcusdt/1m/?x=1",timeout=3) as response:
                self.assertEqual(set(json.load(response)["intervals"]),{"1m"})
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(base+"/account",timeout=3)
            self.assertEqual(error.exception.code,404)
        finally:
            server.shutdown()
            server.server_close()
            worker.join(3)
