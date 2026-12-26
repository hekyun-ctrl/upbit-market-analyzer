"""Offline regression for a five-minute close delivered just after the hour."""
from contextlib import closing
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import lbank_minute_observer as monitor


class BoundaryRetryTests(unittest.TestCase):
    def test_late_close_repairs_same_bucket_without_reusing_older_close(self):
        end = 1797854400  # simultaneous 5m, 15m, 1h and 4h close
        gap = end - 14 * 14400 - 300
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {
            "LBANK_MINUTE_OBSERVER_NOTIFY": "false",
            "LBANK_ZB_ENGINE_DB": os.path.join(root, "engine.sqlite"),
        }):
            path = os.path.join(root, "bars.sqlite")
            client = Mock()
            client.get.side_effect = TimeoutError("offline")
            sender = Mock(side_effect=AssertionError("no notifications"))
            observer = monitor.Observer(path=path, client=client, sender=sender)
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE native_bars(start,open,high,low,close,volume,turnover,period,quality)")
                query = "INSERT INTO native_bars VALUES(?,100,101,99,100,1,100,?,'stream_closed')"
                db.executemany(query, ((t, 300) for t in range(end - 48 * 14400, end - 300, 300) if t != gap))
                db.executemany(query, ((t, 60) for t in range(gap, gap + 300, 60)))
                db.commit()
                self.assertFalse(observer.poll(end + 0.1))
                self.assertNotEqual(observer.higher_cache_stamp, end)
                client.get.assert_not_called()

                db.executemany(query, [(end - 300, 300), (end - 60, 60)])
                db.commit()
                with self.assertRaises(TimeoutError):
                    observer.poll(end + 3)
                self.assertEqual(observer.higher_cache_stamp, end)
                self.assertIsNone(observer.last_minute)
                for tf, count in (("1h", 192), ("4h", 48)):
                    frame = observer.higher_cache[tf]
                    self.assertEqual(frame["last_close_epoch"], end)
                    self.assertEqual(frame["consecutive_latest_bars"], count)

                self.assertFalse(observer.poll(end + 14400.1))
                self.assertNotIn("4h", observer.higher_cache)
                self.assertNotEqual(observer.higher_cache_stamp, end + 14400)
                sender.assert_not_called()
