import asyncio
import json
import os
import tempfile
import unittest
import zlib
from unittest.mock import AsyncMock, patch

from lbank_native_candles import (NativeCandleStore, NativeCandleThread, decode_frame, parse_bar,
                                  MINUTE_REFERENCE_CAPTURE_GRACE, MINUTE_REFERENCE_RETURN_GRACE)


def raw(start, period="1m", close=101., volume=2., updated=None):
    return {"a": "BTCUSDT", "b": period, "c": start, "d": "100",
            "e": str(close), "f": "103", "g": "98", "h": str(volume),
            "i": str(volume*100), "k": updated if updated is not None else start+59}


def frame(bar):
    return {"x": 2, "z": 4, "w": (bar["k"]+1)*1000, "d": bar}


class NativeCandlesTests(unittest.TestCase):
    def make_store(self, path=":memory:", **kwargs):
        store = NativeCandleStore(path, **kwargs)
        self.addCleanup(store.db.close)
        return store

    def test_plain_and_compressed_wire_data(self):
        value = frame(raw(3000))
        encoded = json.dumps(value).encode()
        self.assertEqual(decode_frame(encoded), value)
        self.assertEqual(decode_frame(zlib.compress(encoded)), value)
        with self.assertRaises(ValueError):
            decode_frame(zlib.compress(b"a" * (2*1024*1024)))

    def test_subscription_snapshot_is_never_a_closed_bar(self):
        store = self.make_store()
        store.ingest(frame(raw(3000, "5m")), 1)
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM native_snapshots").fetchone()[0], 1)
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM native_bars").fetchone()[0], 0)

    def test_five_native_minutes_aggregate_only_after_next_minute(self):
        store = self.make_store()
        closed = []
        for i in range(6):
            t = 3000+i*60
            closed += store.ingest(frame(raw(t, updated=t+1)), t+1)
            closed += store.ingest(frame(raw(t, updated=t+59)), t+59)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["volume"], 10)
        self.assertEqual(closed[0]["open"], 100)
        self.assertEqual(closed[0]["high"], 103)
        self.assertEqual(closed[0]["low"], 98)
        self.assertEqual(closed[0]["close"], 101)
        self.assertEqual(store.status()["consecutive_closed_5m"], 1)
        self.assertEqual(store.status()["entry_source_status"], "see_NATIVE_ENTRY_STATUS")

    def test_repeated_updates_replace_volume_instead_of_adding(self):
        store = self.make_store()
        store.ingest(frame(raw(3000, volume=1, updated=3010)), 1)
        store.ingest(frame(raw(3000, volume=2, updated=3059)), 2)
        store.ingest(frame(raw(3000, volume=2, updated=3059)), 3)
        self.assertEqual(store.db.execute("SELECT volume FROM native_bars").fetchone()[0], 2)

    def test_boundary_update_stays_forming_until_next_minute_and_retains_final_volume(self):
        store = self.make_store()
        for i in range(5):
            t = 3000+i*60
            store.ingest(frame(raw(t, updated=t+7, volume=1)), t+7, wall_received=t+8)
            store.ingest(frame(raw(t, updated=t+58, volume=1)), t+58, wall_received=t+59)
            update = t+60+i
            result = store.ingest(frame(raw(t, updated=update, volume=3)), update, wall_received=update)
            self.assertEqual(result, [])
            row = store.db.execute("SELECT quality, updated FROM native_bars WHERE period=60 AND start=?",
                                   (t,)).fetchone()
            self.assertEqual(tuple(row), ("forming", update))
        result, = store.ingest(frame(raw(3300, updated=3307)), 3307, wall_received=3308)
        self.assertEqual((result["start"], result["volume"], result["updated"]), (3000, 15, 3304))
        self.assertEqual(store.db.execute("SELECT received FROM native_arrivals WHERE period=300 AND start=3000").fetchone()[0], 3308)
        self.assertEqual(store.ingest(frame(raw(3300, updated=3360)), 3360, wall_received=3359), [])
        self.assertEqual(store.ingest(frame(raw(3300, updated=3376)), 3376, wall_received=3376), [])
        self.assertEqual(store.current, 3300)  # late rows never force a reconnect
        store.disconnected()
        self.assertEqual(store.ingest(frame(raw(3300, updated=3361)), 3361, wall_received=3361), [])
        self.assertIsNone(store.current)

    def test_late_row_in_batch_does_not_discard_valid_new_minute(self):
        store = self.make_store()
        store.ingest(frame(raw(3000, updated=3059)), 3059, wall_received=3060)
        mixed = {"x": 2, "z": 4, "w": 3062000,
                 "d": [raw(3000, updated=3061), raw(3060, updated=3061)]}
        self.assertEqual(store.ingest(mixed, 3061, wall_received=3062), [])
        self.assertEqual(store.current, 3060)
        self.assertEqual(store.db.execute(
            "SELECT quality FROM native_bars WHERE period=60 AND start=3000"
        ).fetchone()[0], "stream_closed")

    def test_restart_recovers_only_complete_certified_1m_groups(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "repair.sqlite3")
            first = NativeCandleStore(path)
            with first.db:
                for i in range(5):
                    t = 3000 + i*60
                    first.db.execute("INSERT INTO native_bars VALUES(?,?,?,?,?,?,?,?,?,?)",
                                     (60,t,100,103,98,101,2,200,t+59,"stream_closed"))
                for i in range(4):
                    t = 3600 + i*60
                    first.db.execute("INSERT INTO native_bars VALUES(?,?,?,?,?,?,?,?,?,?)",
                                     (60,t,100,103,98,101,2,200,t+59,"stream_closed"))
            first.db.close()
            restored = NativeCandleStore(path)
            try:
                self.assertEqual(restored.recovered_derived_5m, 1)
                self.assertEqual(restored.db.execute(
                    "SELECT COUNT(*) FROM native_bars WHERE period=300 AND quality='stream_closed'"
                ).fetchone()[0], 1)
                self.assertEqual(restored.db.execute(
                    "SELECT COUNT(*) FROM native_bars WHERE period=300 AND start=3600"
                ).fetchone()[0], 0)
            finally:
                restored.db.close()
            again = NativeCandleStore(path)
            try:
                self.assertEqual(again.recovered_derived_5m, 0)
            finally:
                again.db.close()

    def test_stored_history_survives_new_gap(self):
        store = self.make_store()
        with store.db:
            store.db.execute("INSERT INTO native_bars VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (300, 3000, 100, 103, 98, 101, 2, 200, 3299, "stream_closed"))
        store.server_time = 3900
        status = store.status()
        self.assertEqual(status["stored_closed_5m"], 1)
        self.assertEqual(status["consecutive_closed_5m"], 0)

    def test_late_revision_to_an_older_bar_is_ignored_without_resetting_stream(self):
        store = self.make_store()
        store.ingest(frame(raw(3000, updated=3059)), 3059, wall_received=3060)
        store.ingest(frame(raw(3060, updated=3061)), 3061, wall_received=3062)
        self.assertEqual(store.ingest(frame(raw(3000, updated=3067, close=102)), 3067, wall_received=3068), [])
        row = store.db.execute("SELECT quality,close FROM native_bars WHERE period=60 AND start=3000").fetchone()
        self.assertEqual(tuple(row), ("stream_closed", 101))
        self.assertEqual(store.current, 3060)

    def test_real_lbank_rollover_retains_the_late_update_before_publication(self):
        # Public BTCUSDT frames observed 2026-11-25 07:14 KST. The
        # second update to the old minute followed the first new-minute frame.
        end = 1795558440
        prior = dict(raw(end-60, updated=end), d="59939.8", e="59928.4",
                     f="59951.4", g="59923.9", h="0.2835", i="16991.25361")
        successor = dict(raw(end, updated=end), d="59928.5", e="59928.5",
                         f="59928.5", g="59928.4", h="0.0010", i="59.92843")
        revised = dict(prior, k=end+1, e="59928.5", h="0.2837", i="17003.23931")
        active = dict(prior, k=end-1, h="0.2814", i="16865.40087")
        store = self.make_store(reconcile_closes=True)
        for candle, at in ((active, -.711), (prior, .098), (successor, .874), (revised, 1.910)):
            store.ingest(frame(candle), end+at, wall_received=end+at)
        row = store.db.execute("SELECT volume,quality FROM native_bars WHERE period=60 AND start=?",
                               (end-60,)).fetchone()
        self.assertEqual(tuple(row), (0.2837, "forming"))
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM native_arrivals").fetchone()[0], 0)
        store.flush_minute(end+2.01)
        row = store.db.execute("SELECT volume,turnover,quality FROM native_bars WHERE period=60 AND start=?",
                               (end-60,)).fetchone()
        self.assertEqual(tuple(row), (0.2837, 17003.23931, "stream_closed"))
        self.assertEqual(store.db.execute("SELECT received FROM native_arrivals WHERE start=?",
                                          (end-60,)).fetchone()[0], end+2)
        store.ingest(frame(dict(revised, k=end+2, h="0.2838")), end+2.1, wall_received=end+2.1)
        self.assertEqual(store.db.execute("SELECT volume FROM native_bars WHERE start=?",
                                         (end-60,)).fetchone()[0], 0.2837)
        self.assertEqual(store.current, end)

    def test_final_reference_applies_only_with_continuity_and_two_matching_routes(self):
        for routes, high, final_volume, expected in (
                (("route-a", "route-b"), 103, 3, 3),
                (("route-a",), 103, 3, 2),
                (("route-a", "route-b"), 102, 3, 2),
                (("route-a", "route-b"), 103, 1, 2)):
            with self.subTest(routes=routes, high=high, final_volume=final_volume):
                store = self.make_store(reconcile_closes=True)
                store.ingest(frame(raw(3000, volume=2)), 3059, wall_received=3059.2)
                store.ingest(frame(raw(3060, updated=3060)), 3060.6, wall_received=3060.6)
                store.reference_minute(dict(start=3000, updated=3060, corroborated_routes=routes,
                    open=100, high=high, low=98, close=101, volume=final_volume,
                    turnover=final_volume*100), 3061.0)
                store.flush_minute(3062.1)
                row = store.db.execute("SELECT volume,quality FROM native_bars WHERE start=3000").fetchone()
                self.assertEqual(tuple(row), (expected, "stream_closed"))
                arrival = store.db.execute("SELECT source FROM native_arrivals WHERE start=3000").fetchone()[0]
                self.assertEqual(arrival.endswith("_with_final_reply"), expected != 2)

    def test_disconnect_while_final_update_is_pending_does_not_certify_either_minute(self):
        store = self.make_store(reconcile_closes=True)
        store.ingest(frame(raw(3000)), 3059, wall_received=3059.2)
        store.ingest(frame(raw(3060, updated=3060)), 3060.7, wall_received=3060.7)
        store.disconnected()
        self.assertEqual(store.flush_minute(3062), [])
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM native_arrivals").fetchone()[0], 0)
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM native_bars WHERE quality='gap'").fetchone()[0], 2)

    def dual_reference(self, start, **changes):
        end = start+60
        ref = dict(start=start, updated=end, server_ms=end*1000+500,
                   received_ms=end*1000+700,
                   corroborated_routes=["wss://uuws.lbank.com/ws/v3",
                                        "wss://uuws.rerrkvifj.com/ws/v3"],
                   open=100, high=103, low=98, close=101, volume=2, turnover=200)
        ref.update(changes)
        return ref

    def test_dual_reference_repairs_disconnected_minute_and_preserves_arrival(self):
        store = self.make_store(reconcile_closes=True)
        store.ingest(frame(raw(3000, volume=1)), 3059, wall_received=3059.2)
        store.disconnected()
        ref = self.dual_reference(3000)
        self.assertEqual(store.recover_reference_minute(ref, 3062.1), [])
        row = store.db.execute("SELECT quality,volume FROM native_bars WHERE start=3000").fetchone()
        self.assertEqual(tuple(row), ("stream_closed", 2))
        arrival = store.db.execute("SELECT received,source FROM native_arrivals WHERE start=3000").fetchone()
        self.assertEqual(tuple(arrival), (3062,"lbank_native_dual_final_reply_recovery"))
        store.ingest(frame(raw(3000, volume=3, updated=3059)), 3063, wall_received=3063)
        self.assertEqual(store.db.execute("SELECT volume FROM native_bars WHERE start=3000").fetchone()[0], 2)
        store.recover_reference_minute(self.dual_reference(3000, volume=3, turnover=300), 3064)
        self.assertEqual(store.db.execute("SELECT volume FROM native_bars WHERE start=3000").fetchone()[0], 2)

    def test_recovered_missing_minute_restores_five_minute_aggregation(self):
        store = self.make_store(reconcile_closes=True)
        with store.db:
            for t in (3000,3060,3180,3240):
                store.db.execute("INSERT INTO native_bars VALUES(?,?,?,?,?,?,?,?,?,?)",
                                 (60,t,100,103,98,101,2,200,t+60,"stream_closed"))
        closed, = store.recover_reference_minute(self.dual_reference(3120), 3303)
        self.assertEqual((closed["start"],closed["volume"],closed["close"]), (3000,10,101))
        self.assertEqual(store.db.execute("SELECT received FROM native_arrivals WHERE period=300 AND start=3000").fetchone()[0], 3303)
        self.assertEqual(store.recover_reference_minute(self.dual_reference(3120), 3304), [])

    def test_recovery_rejects_single_route_wrong_time_and_invalid_geometry(self):
        for changes in ({"corroborated_routes":["wss://uuws.lbank.com/ws/v3"]},
                        {"server_ms":3059000}, {"received_ms":3066000},
                        {"updated":3059}, {"high":99}, {"volume":-1},
                        {"turnover":9999}, {"close":float("nan")}):
            with self.subTest(changes=changes):
                store = self.make_store(reconcile_closes=True)
                self.assertEqual(store.recover_reference_minute(self.dual_reference(3000, **changes), 3064), [])
                self.assertEqual(store.db.execute("SELECT COUNT(*) FROM native_bars").fetchone()[0], 0)
        store = self.make_store(reconcile_closes=True)
        store.recover_reference_minute(self.dual_reference(3000), 3061.5)
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM native_bars").fetchone()[0], 0)

    def test_recovery_refuses_partial_conflict(self):
        store = self.make_store(reconcile_closes=True)
        store.ingest(frame(raw(3000, volume=3)), 3059, wall_received=3059.2)
        store.disconnected()
        store.recover_reference_minute(self.dual_reference(3000), 3062.1)
        self.assertEqual(tuple(store.db.execute("SELECT quality,volume FROM native_bars").fetchone()), ("gap",3))

    def test_delayed_boundary_dual_reply_repairs_gap_without_reopening_successor(self):
        store = self.make_store(reconcile_closes=True)
        store.ingest(frame(raw(3000, volume=1, updated=3059)), 3035, wall_received=3059)
        store.ingest(frame(raw(3000, volume=1, updated=3060)), 3036, wall_received=3060)
        with self.assertLogs("lbank_native_candles", level="WARNING") as logs:
            store.ingest(frame(raw(3060, updated=3062)), 3060, wall_received=3062)
        self.assertIn("receipt_interval", " ".join(logs.output))
        self.assertEqual(store.db.execute("SELECT quality FROM native_bars WHERE start=3000").fetchone()[0], "gap")
        ref = self.dual_reference(3000, server_ms=3063400, received_ms=3063600, updated=3060)
        store.recover_reference_minute(ref, 3066)
        row = store.db.execute("SELECT quality,volume FROM native_bars WHERE start=3000").fetchone()
        self.assertEqual(tuple(row), ("stream_closed", 2))
        self.assertEqual(store.current, 3060)
        self.assertEqual(store.db.execute("SELECT received FROM native_arrivals WHERE start=3000").fetchone()[0], 3066)

    def test_recovery_rejects_older_independent_update(self):
        store = self.make_store(reconcile_closes=True)
        store.ingest(frame(raw(3000, volume=1, updated=3059)), 3059, wall_received=3059)
        store.ingest(frame(raw(3000, volume=1, updated=3061)), 3061, wall_received=3062)
        store.disconnected()
        store.recover_reference_minute(self.dual_reference(3000), 3066)
        self.assertEqual(store.db.execute("SELECT quality FROM native_bars WHERE start=3000").fetchone()[0], "gap")

    def test_capture_allows_cleanup_beyond_evidence_deadline(self):
        async def exercise():
            collector = NativeCandleThread(":memory:")
            reference = self.dual_reference(3000)
            with patch("lbank_native_candles.time.time", return_value=3059), \
                 patch("lbank_zb.candle_evidence.capture_reference", new=AsyncMock(return_value=reference)) as capture:
                original = asyncio.wait_for
                with patch("lbank_native_candles.asyncio.wait_for", wraps=original) as wait:
                    result, reason = await collector._capture_minute_reference(None, 3060)
                self.assertEqual((result, reason), (reference, "dual_reference"))
                capture.assert_awaited_once_with(None, 3060, period=60, grace=MINUTE_REFERENCE_CAPTURE_GRACE)
                self.assertEqual(wait.call_args.kwargs["timeout"],
                                 1 + MINUTE_REFERENCE_CAPTURE_GRACE + MINUTE_REFERENCE_RETURN_GRACE)
        asyncio.run(exercise())

    def test_capture_reports_single_route(self):
        async def exercise():
            collector = NativeCandleThread(":memory:")
            ref = self.dual_reference(3000, corroborated_routes=["wss://uuws.lbank.com/ws/v3"])
            with patch("lbank_native_candles.time.time", return_value=3059), \
                 patch("lbank_zb.candle_evidence.capture_reference", new=AsyncMock(return_value=ref)):
                self.assertEqual(await collector._capture_minute_reference(None, 3060), (None, "single_route"))
        asyncio.run(exercise())

    def test_gap_at_boundary_prevents_closure(self):
        store = self.make_store()
        store.ingest(frame(raw(3000)), 1)
        store.ingest(frame(raw(3060)), 25)
        self.assertEqual(store.db.execute("SELECT quality FROM native_bars WHERE start=3000").fetchone()[0], "gap")

    def test_missing_minute_is_not_synthetic_flat_candle(self):
        store = self.make_store()
        store.ingest(frame(raw(3000)), 1)
        store.ingest(frame(raw(3120)), 2)
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM native_bars WHERE start=3060").fetchone()[0], 0)
        self.assertEqual(store.status()["consecutive_closed_5m"], 0)

    def test_out_of_order_candle_and_old_update_are_ignored(self):
        store = self.make_store()
        store.ingest(frame(raw(3060, close=102, updated=3110)), 1)
        store.ingest(frame(raw(3000)), 2)
        store.ingest(frame(raw(3060, close=100, updated=3100)), 3)
        row = store.db.execute("SELECT * FROM native_bars").fetchone()
        self.assertEqual(row["close"], 102)
        self.assertEqual(row["start"], 3060)

    def test_restart_and_disconnect_do_not_certify_incomplete_bars(self):
        with tempfile.TemporaryDirectory() as directory:
            p = os.path.join(directory, "native.sqlite3")
            store = NativeCandleStore(p)
            store.ingest(frame(raw(3000)), 1)
            store.db.close()
            restored = NativeCandleStore(p)
            try:
                self.assertEqual(restored.db.execute("SELECT quality FROM native_bars").fetchone()[0], "gap")
                restored.ingest(frame(raw(3060)), 2)
                restored.disconnected()
                self.assertIsNone(restored.current)
                self.assertEqual(restored.db.execute("SELECT quality FROM native_bars WHERE start=3060").fetchone()[0], "gap")
            finally:
                restored.db.close()

    def test_invalid_symbol_geometry_nonfinite_or_unaligned_timestamp_rejected(self):
        for change in ({"a":"mBTCUSDT"}, {"b":"15m"}, {"c":3001},
                       {"f":"99"}, {"h":"-1"}, {"e":"NaN"}, {"k":3060}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                parse_bar(dict(raw(3000), **change))

    def test_rsi_requires_contiguous_recent_history_and_never_switches_entries(self):
        store = self.make_store()
        with store.db:
            for i in range(250):
                p, t = 100+i, 3000+i*300
                store.db.execute("INSERT INTO native_bars VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (300,t,p,p+1,p-1,p,1,p,t+299,"stream_closed"))
        store.server_time = 3000+250*300
        status = store.status()
        self.assertEqual(status["rsi14_wilder"],100)
        self.assertTrue(status["native_history_ready"])
        self.assertEqual(status["entry_source_status"], "see_NATIVE_ENTRY_STATUS")
        store.server_time += 300
        self.assertIsNone(store.status()["rsi14_wilder"])


if __name__ == "__main__":
    unittest.main()
