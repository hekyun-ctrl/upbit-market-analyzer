"""Replay only dual-route trade snapshots captured at the original close."""
import asyncio
import logging
import time

import aiohttp

from lbank_native_candles import NativeCandleStore
from lbank_zb.candle_evidence import closed_reply, FIELDS, REFERENCE_URL, WS_URL

LOG = logging.getLogger("lbank_restart")
URL = "http://btc-minute-backup.railway.internal:8080/minutes"


def validate(pair, requested):
    if not isinstance(pair, list) or len(pair) != 2:
        return None
    replies = []
    for item, route in zip(pair, (WS_URL, REFERENCE_URL)):
        if "wss://" + item["host"] + "/ws/v3" != route:
            return None
        raw = item["raw"]
        start = raw["c"]
        if type(start) is not int or start not in requested or start % 60:
            return None
        received = item["received_ms"]
        if type(received) is not int or received > (start+65)*1000:
            return None
        frame = dict(x=2, z=3, y="archived", w=item["server_ms"], d=[raw])
        ref = closed_reply(frame, "archived", start+60, received, route, period=60, grace=5)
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


async def restore(store):
    # Isolate private traffic from exchange proxies and keep live ingestion running.
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
        offset = 0
        gaps = []
        checked = None
        while True:
            try:
                gaps = missing(store, time.time())
                if gaps:
                    if offset >= len(gaps):
                        offset = 0
                    batch = gaps[:10] + gaps[max(10,offset):max(10,offset)+50]
                    offset = max(10,offset)+50
                    async with session.get(URL, params=[("s",str(s)) for s in batch],
                                           allow_redirects=False) as resp:
                        resp.raise_for_status()
                        pairs = await resp.json()
                    if not isinstance(pairs,list) or len(pairs)>len(batch):
                        raise ValueError("invalid batch")
                    for pair in pairs:
                        try:
                            ref = validate(pair,batch)
                            if ref:
                                store.recover_reference_minute(ref,time.time(), archived=True)
                        except (KeyError, TypeError, ValueError, ArithmeticError):
                            LOG.warning("BACKUP_INVALID_RECORD")
                        await asyncio.sleep(0)
                    remaining = missing(store,time.time())
                    LOG.info("BACKUP_SYNC gaps=%d returned=%d remaining=%d newest_gap=%s",
                             len(gaps),len(pairs),len(remaining),remaining[0] if remaining else None)
                # Exercise the actual replay path on an isolated database, even
                # when a fast deployment finished between minute boundaries.
                bucket = int(time.time()-8)//300*300-300
                if checked != bucket:
                    starts = list(range(bucket,bucket+300,60))
                    async with session.get(URL, params=[("s",str(s)) for s in starts],
                                           allow_redirects=False) as resp:
                        resp.raise_for_status()
                        sample = await resp.json()
                    shadow = NativeCandleStore(":memory:", reconcile_closes=True)
                    shadow.shadow = True
                    try:
                        for pair in sample:
                            ref = validate(pair,starts)
                            if ref:
                                shadow.recover_reference_minute(ref,time.time(),archived=True)
                        row = shadow.db.execute("SELECT * FROM native_bars WHERE period=300").fetchone()
                        live = store.db.execute("SELECT * FROM native_bars WHERE period=300 AND start=? AND quality='stream_closed'",(bucket,)).fetchone()
                        match = bool(row and live and all(row[k]==live[k] for k in FIELDS))
                        LOG.info("BACKUP_SELFTEST bucket=%d samples=%d rebuilt=%s match_live=%s",bucket,len(sample),bool(row),match)
                        checked = bucket
                    finally:
                        shadow.db.close()
            except Exception as exc:
                LOG.warning("BACKUP_RETRY reason=%s", type(exc).__name__)
            await asyncio.sleep(15 if offset and offset < len(gaps or []) else 45)
