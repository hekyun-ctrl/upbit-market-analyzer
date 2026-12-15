"""Replay only dual-route trade snapshots captured at the original close."""
import asyncio
import logging
from contextlib import closing
import time

import aiohttp

from lbank_native_candles import NativeCandleStore
from lbank_zb.candle_evidence import compare, closed_reply, FIELDS, REFERENCE_URL, WS_URL

LOG = logging.getLogger("lbank_restart")
URL = "http://btc-minute-backup.railway.internal:8080/minutes"


def validate(pair, requested, period=60):
    if not isinstance(pair, list) or len(pair) != 2:
        return None
    replies = []
    for item, route in zip(pair, (WS_URL, REFERENCE_URL)):
        if "wss://" + item["host"] + "/ws/v3" != route:
            return None
        raw = item["raw"]
        start = raw["c"]
        if type(start) is not int or start not in requested or start % period:
            return None
        received = item["received_ms"]
        if type(received) is not int or received > (start+period+5)*1000:
            return None
        frame = dict(x=2, z=3, y="archived", w=item["server_ms"], d=[raw])
        ref = closed_reply(frame, "archived", start+period, received, route, period=period, grace=5)
        if not ref:
            return None
        replies.append(ref)
    if any(replies[0][k] != replies[1][k] for k in ("start", *FIELDS)):
        return None
    return dict(max(replies, key=lambda r: (r["updated"], r["server_ms"])),
                corroborated_routes=[WS_URL, REFERENCE_URL])


def missing(store, now):
    end = int(now-8)//60*60
    first = end-1440*60
    sealed = {r[0] for r in store.db.execute(
        "SELECT start FROM native_bars WHERE period=60 AND start>=? AND quality='stream_closed'",
        (first,))}
    return [s for s in range(end-60, first-1, -60) if s not in sealed]


def rebuild(store, bucket, pairs, now, audit=False):
    if bucket%300 or now<bucket+308:
        return 'too_early'
    starts = list(range(bucket,bucket+300,60))
    refs = {}
    five = None
    for pair in pairs:
        if pair[0]['raw']['b']=='5m':
            five = validate(pair,[bucket],300)
        else:
            ref = validate(pair,starts)
            if ref:
                refs[ref['start']] = ref
    if not five:
        return 'no_5m'
    pending = []
    shadow = NativeCandleStore(':memory:',reconcile_closes=True)
    with closing(shadow.db) as db:
        for s in starts:
            row = store.db.execute("SELECT * FROM native_bars WHERE period=60 AND start=?", (s,)).fetchone()
            if not audit and row and row['quality']=='stream_closed':
                db.execute('INSERT INTO native_bars VALUES(?,?,?,?,?,?,?,?,?,?)', tuple(row))
                continue
            if s not in refs:
                return 'no_1m'
            pending.append(refs[s])
        shadow.shadow = True
        for ref in pending:
            shadow.recover_reference_minute(ref,now,archived=True)
        bar = shadow._aggregate(bucket)
        status, ok = compare(five,bar)
        if not ok:
            return status if status!='matched' else 'zero_volume'
    if audit:
        live = store.db.execute("SELECT * FROM native_bars WHERE period=300 AND start=? AND quality='stream_closed'",(bucket,)).fetchone()
        return 'live_'+compare(five,live)[0]
    # No await between conflict checks and inserts on the sole writer thread.
    from lbank_native_candles import consistent_final_minute
    for ref in pending:
        row = store.db.execute("SELECT * FROM native_bars WHERE period=60 AND start=?", (ref['start'],)).fetchone()
        if row and (row['updated'] > ref['updated'] or not consistent_final_minute(row,{k:float(ref[k]) for k in FIELDS})):
            return 'partial_conflict'
    for ref in pending:
        store.recover_reference_minute(ref,now,archived=True)
    return 'verified_replay'


async def restore(store):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
        offset = 0
        checked = None
        while True:
            delay = 45
            try:
                now = time.time()
                latest = int(now-8)//300*300-300
                gaps = sorted({s//300*300 for s in missing(store,now) if s<latest+300},reverse=True)
                if offset>=len(gaps):
                    offset=0
                buckets = set(gaps[:2]+gaps[max(2,offset):max(2,offset)+7])
                offset=max(2,offset)+7
                if offset<len(gaps):
                    delay=15
                if checked!=latest:
                    buckets.add(latest)
                if buckets:
                    keys=[str(k) for b in buckets for k in [-b,*range(b,b+300,60)]]
                    async with session.get(URL,params=[('s',k) for k in keys],allow_redirects=False) as resp:
                        resp.raise_for_status()
                        pairs=await resp.json()
                    if not isinstance(pairs,list) or len(pairs)>len(keys):
                        raise ValueError('invalid batch')
                    for b in sorted(buckets):
                        group=[p for p in pairs if p[0]['raw']['c']//300*300==b]
                        if b in gaps and group:
                            LOG.info('BACKUP_RECOVERY bucket=%d result=%s',b,rebuild(store,b,group,time.time()))
                        if b==latest and checked!=latest:
                            LOG.info('BACKUP_SELFTEST bucket=%d samples=%d result=%s',b,len(group),rebuild(store,b,group,time.time(),True))
                            checked=latest
                        await asyncio.sleep(0)
                    LOG.info('BACKUP_SYNC gap_buckets=%d samples=%d',len(gaps),len(pairs))
            except Exception as exc:
                LOG.warning('BACKUP_RETRY reason=%s', type(exc).__name__)
            await asyncio.sleep(delay)
