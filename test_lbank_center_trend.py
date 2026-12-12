"""V7 centre/timing separation and sealed-hour hysteresis regression tests."""
import unittest

from lbank_trend_guard import center_trend, apply_center_guard


def frames(hour, score, fifteen=4, five=4, qscore=None):
    d = 1 if score >= 0 else -1
    return {
        "1h": {"ready": True, "last_start": hour, "score": score,
               "close": 47000+d*100, "ema21": 47000, "ema9_slope": d*20},
        "15m": {"ready": True, "score": fifteen},
        "5m": {"ready": True, "score": five},
        "4h": {"ready": qscore is not None, "score": qscore},
    }


def evaluate(f, previous=None, timing=1):
    return apply_center_guard({
        "frames": f, "preferred_direction": timing, "direction": timing,
        "forming_direction": 0, "phase": "confirmed", "invalidation": 46900,
    }, previous)


class CenterTrendTests(unittest.TestCase):
    def test_intrahour_countertrend_does_not_flip_center(self):
        a = evaluate(frames(3600, -5, -4, -5), timing=-1)
        self.assertEqual(a["center_direction"], -1)
        b = evaluate(frames(3600, -5, 5, 5), a)
        self.assertEqual(b["center_direction"], -1)
        self.assertEqual(b["timing_direction"], 1)
        self.assertEqual(b["preferred_direction"], 0)
        self.assertEqual(b["guard_reason"], "center_countertrend")

    def test_opposite_hour_suspends_then_two_distinct_closes_confirm(self):
        for d in (1, -1):
            a = evaluate(frames(3600, 5*d, 5*d, 5*d), timing=d)
            b = evaluate(frames(7200, -3*d, -4*d, -4*d), a, timing=-d)
            self.assertEqual(b["center_reference_direction"], d)
            self.assertEqual(b["center_direction"], 0)
            self.assertEqual(b["center_state"]["count"], 1)
            for _ in range(10):
                b = evaluate(frames(7200, -4*d, -5*d, -5*d), b, timing=-d)
                self.assertEqual(b["center_state"]["count"], 1)
                self.assertEqual(b["preferred_direction"], 0)
            c = evaluate(frames(10800, -4*d, -5*d, -5*d), b, timing=-d)
            self.assertEqual(c["center_direction"], -d)
            self.assertEqual(c["preferred_direction"], -d)

    def test_weak_hour_and_gap_do_not_count_as_reversal(self):
        a = evaluate(frames(3600, -4), timing=-1)
        b = evaluate(frames(7200, 1), a)
        self.assertEqual(b["center_direction"], 0)
        self.assertEqual(b["center_reference_direction"], -1)
        self.assertEqual(b["center_state"]["count"], 0)
        c = evaluate(frames(10800, 3), b)
        d = evaluate(frames(18000, 3), c)
        self.assertEqual(d["center_state"]["count"], 1)
        self.assertEqual(d["center_direction"], 0)

    def test_missing_hour_and_conflicting_four_hour_suspend(self):
        a = evaluate(frames(3600, -4), timing=-1)
        f = frames(7200, -4)
        f["1h"] = {"ready": False}
        b = evaluate(f, a, timing=-1)
        self.assertEqual(b["center_direction"], 0)
        self.assertEqual(b["center_phase"], "unavailable")
        self.assertEqual(b["preferred_direction"], 0)
        c = evaluate(frames(7200, -4, qscore=4), b, timing=-1)
        self.assertEqual(c["center_phase"], "higher_frame_conflict")
        self.assertEqual(c["preferred_direction"], 0)

    def test_fifteen_alignment_required_for_opposite_anchor(self):
        a = evaluate(frames(3600, -4), timing=-1)
        b = evaluate(frames(7200, 3, -4), a)
        c = evaluate(frames(10800, 4, -4), b)
        self.assertEqual(c["center_direction"], 0)
        self.assertEqual(c["center_reference_direction"], -1)
        d = evaluate(frames(14400, 4, 4), c)
        self.assertEqual(d["center_direction"], 1)

    def test_v6_hourly_state_migration_ignores_fast_preference(self):
        old = {"frames": frames(3600, -4), "preferred_direction": 1}
        state = center_trend(frames(3600, -4), old)
        self.assertEqual(state["anchor"], -1)
        self.assertEqual(state["direction"], -1)
        self.assertEqual(state["count"], 0)


if __name__ == "__main__":
    unittest.main()
