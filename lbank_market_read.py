"""Bounded public-market-only, read-only view. No account or trading data."""
import json
import logging
import math
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

LOG = logging.getLogger("lbank_market_read")
PERIODS = {"1m":60,"5m":300,"15m":900,"1h":3600,"4h":14400}
MAX_BARS = 250
ROOT = "/market/btcusdt"

def read_bars(db, period, now, limit=MAX_BARS):
    if period not in PERIODS.values() or not 1 <= limit <= MAX_BARS:
        raise ValueError("invalid interval or limit")
    base = 60 if period == 60 else 300
    expected = int(now)//period*period-period
    earliest = expected-(limit-1)*period
    rows = db.execute("""SELECT start,open,high,low,close,volume,turnover
      FROM native_bars WHERE period=? AND quality='stream_closed'
      AND start>=? AND start+?<=? ORDER BY start""",
      (base,earliest,base,int(now))).fetchall()
    groups = {}
    for start,o,h,l,c,v,t in rows:
        if start % base or any(x is None or not math.isfinite(x) for x in (o,h,l,c,v,t)):
            continue
        if min(o,h,l,c)<=0 or l>min(o,c) or h<max(o,c) or v<0 or t<0:
            continue
        groups.setdefault(start//period*period,[]).append((start,o,h,l,c,v,t))
    bars = []
    for start, block in sorted(groups.items()):
        if start > expected or [r[0] for r in block] != list(range(start,start+period,base)):
            continue
        bars.append([start,block[0][1],max(r[2] for r in block),min(r[3] for r in block),
                     block[-1][4],sum(r[5] for r in block),sum(r[6] for r in block)])
    count=0
    for row in reversed(bars):
        if row[0] != expected-count*period:
            break
        count+=1
    last=bars[-1][0]+period if bars else None
    # During boundary grace the previous closed bar may still be published.
    status="fresh" if count else "boundary_pending" if last==expected and now%period<15 else "stale_or_missing"
    return {"period_seconds":period,"source":"lbank_native_stream_1m" if period==60 else "lbank_native_1m_derived",
            "price_type":"trade_chart_stream","independent_close_verified":False,
            "expected_close_epoch":expected+period,"last_close_epoch":last,
            "age_seconds":None if last is None else int(now)-last,
            "status":status,"consecutive_latest_bars":count,"bar_count":len(bars),
            "missing_in_requested_window":limit-len(bars),
            "columns":["start_epoch","open","high","low","close","volume","turnover"],
            "bars":bars}

def snapshot(path, intervals, now=None, compact=False):
    now=time.time() if now is None else now
    result={"venue":"LBank","symbol":"BTCUSDT","market":"linear_perpetual",
            "generated_epoch":int(now),"closed_only":True,"intervals":{}}
    # Read only one fixed database path from server configuration, never user input.
    uri=Path(path).resolve().as_uri()+"?mode=ro"
    db=sqlite3.connect(uri,uri=True,timeout=1)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        for name in intervals:
            data=read_bars(db,PERIODS[name],now)
            if compact:
                data["bars"]=data["bars"][-3:]
            result["intervals"][name]=data
    finally:
        db.close()
    return result

def make_handler(path):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()
        def log_message(self,*args):
            pass
        def reply(self, status, data):
            payload=json.dumps(data,allow_nan=False,separators=(",",":")).encode()
            self.send_response(status)
            self.send_header("Content-Type","application/json")
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Content-Length",str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        def do_GET(self):
            # Browser links and proxies may add a trailing slash or query string.
            # Root is a safe alias for the public BTCUSDT summary.
            try:
                path_only=urlsplit(self.path).path.rstrip("/").lower() or "/"
            except ValueError:
                return self.reply(400,{"error":"invalid_request"})
            if path_only in ("/",ROOT):
                names=list(PERIODS)
                compact=True
            elif path_only in [ROOT+"/"+k for k in PERIODS]:
                names=[path_only.rsplit("/",1)[1]]
                compact=False
            else:
                return self.reply(404,{"error":"not_found","valid_paths":["/",ROOT]+[ROOT+"/"+k for k in PERIODS]})
            try:
                data=snapshot(path,names,compact=compact)
            except (sqlite3.Error,OSError,ValueError):
                return self.reply(503,{"error":"market_data_unavailable","generated_epoch":int(time.time())})
            self.reply(200,data)
    return Handler

def start_market_reader():
    path=os.getenv("LBANK_NATIVE_CANDLE_DB","/data/lbank_native_candles.sqlite3")
    def serve():
        try:
            # Single worker; no upstream requests or mutable state per client.
            server=HTTPServer(("0.0.0.0",8080),make_handler(path))
            LOG.info("MARKET_READ_READY port=8080 scope=public_btcusdt_only")
            server.serve_forever()
        except Exception as exc:
            LOG.warning("MARKET_READ_FAILED type=%s existing_monitor_unchanged=true",type(exc).__name__)
    threading.Thread(target=serve,name="lbank-market-read",daemon=True).start()
