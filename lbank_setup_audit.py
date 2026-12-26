"""Read-only market reconstruction and isolated, non-trading outcome samples."""
import json
import logging
import math
import sqlite3
from contextlib import closing
from itertools import groupby

LOG = logging.getLogger(__name__)


def missing_blocks(db, base, first, end):
    """Recover only complete UTC-aligned blocks of five native closed minutes."""
    rows = db.execute("""SELECT start,open,high,low,close,volume,turnover
        FROM native_bars WHERE period=60 AND quality='stream_closed'
        AND start>=? AND start<? ORDER BY start""", (first, end))
    for start, group in groupby(rows, key=lambda r: r[0] // 300 * 300):
        if start in base or start + 300 > end:
            continue
        block = list(group)
        if [r[0] for r in block] != list(range(start, start + 300, 60)):
            continue
        if not all(valid_row(row) for row in block):
            continue
        yield [start, block[0][1], max(r[2] for r in block), min(r[3] for r in block),
               block[-1][4], sum(r[5] for r in block), sum(r[6] for r in block)]


def valid_row(row):
    if not all(isinstance(v, (float, int)) and math.isfinite(v) for v in row[1:]):
        return False
    _, opening, high, low, close, volume, turnover = row
    return (0 < low <= min(opening, close) <= max(opening, close) <= high
            and volume >= 0 and turnover >= 0)


def track(path, report, bar, net):
    """One sample per direction, episode and reason per rolling hour."""
    minute = int(bar[0]) + 60
    if not 0 <= report["at"] - minute < 60 or not valid_row(bar):
        return
    audit = report.get("setup_audit") or {}
    with closing(sqlite3.connect(path, timeout=0.25)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS outcomes(
            id TEXT PRIMARY KEY, start INTEGER, last INTEGER, sample TEXT, result TEXT)""")
        for key, start, last, raw, result in db.execute("SELECT * FROM outcomes").fetchall():
            if minute <= last:
                continue
            sample = json.loads(raw)
            age = (minute - start) // 60
            direction = sample["direction"]
            entry = sample["entry"]
            target = sample.get("target")
            if result == "open":
                stop_hit = bar[3] <= sample["stop"] if direction == 1 else bar[2] >= sample["stop"]
                hit = target is not None and (bar[2] >= target if direction == 1 else bar[3] <= target)
                if minute - last != 60:
                    result = "unknown_gap"
                elif (hit or stop_hit) and (hit and stop_hit or (age == 1 and sample["delay"])):
                    result = "ambiguous"
                elif stop_hit:
                    result = "stop"
                elif hit:
                    result = "target"
            if age in (15, 30, 60) or minute - last != 60:
                mark = net(direction, entry, bar[4])
                pnl = None
                if result in ("target", "stop"):
                    pnl = net(direction, entry, sample[result], result == "stop")
                elif result == "open":
                    pnl = mark
                LOG.info("V6_OUTCOME key=%s start=%s minutes=%s first=%s mark_net=%s exit_net=%s",
                         key, start, age, result, round(mark, 3), None if pnl is None else round(pnl, 3))
            if age >= 60:
                db.execute("DELETE FROM outcomes WHERE id=?", (key,))
            else:
                db.execute("UPDATE outcomes SET last=?,result=? WHERE id=?", (minute, result, key))
        if "stop" in audit:
            key = f"{audit.get('episode')}:{audit['direction']}:{audit['reason']}"
            sample = dict(audit, delay=report["at"] - minute)
            db.execute("INSERT OR IGNORE INTO outcomes VALUES(?,?,?,?, 'open')",
                       (key, minute, minute, json.dumps(sample, allow_nan=False)))
