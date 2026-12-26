import sqlite3
import tempfile
import unittest
from pathlib import Path

from lbank_setup_audit import missing_blocks, track


class AuditTest(unittest.TestCase):
    def test_complete_native_minutes_only(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE native_bars(start,open,high,low,close,volume,turnover,period,quality)")
        for start in range(0, 900, 60):
            if start != 360:
                db.execute("INSERT INTO native_bars VALUES(?,10,11,9,10,1,10,60,'stream_closed')", (start,))
        self.assertEqual(list(missing_blocks(db, {600: []}, 0, 900)), [[0,10,11,9,10,5,50]])
        db.execute("UPDATE native_bars SET high=8 WHERE start=60")
        self.assertEqual(list(missing_blocks(db, {}, 0, 600)), [])

    def test_first_hit_gap_and_deduplication(self):
        for direction, high, low, step, expected in [
                (1, 111, 98, 60, "target"), (-1, 111, 98, 60, "stop"),
                (1, 111, 89, 60, "ambiguous"), (1, 111, 98, 120, "unknown_gap")]:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                path = str(Path(tmp) / "samples.db")
                sample = dict(direction=direction, entry=100, stop=100-direction*10,
                              target=100+direction*10, reason="first_barrier")
                def tick(t, hi, lo):
                    track(path, {"at": t+62, "setup_audit": sample},
                          [t,100,hi,lo,100,1,100], lambda d,e,x,stop=False: d*(x-e))
                tick(0,101,99)
                tick(60,101,99)
                tick(60+step,high,low)
                db = sqlite3.connect(path)
                try:
                    self.assertEqual(db.execute("SELECT result FROM outcomes").fetchall(), [(expected,)])
                finally:
                    db.close()
