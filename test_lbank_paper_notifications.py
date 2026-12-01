import ast
import json
import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from lbank_paper_notifications import PaperNotifications
from lbank_performance import PerformanceBook


class PaperNotificationsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.now=1800000000.;self.messages=[]
        self.path=str(self.root/'study.db');self.book=PerformanceBook(self.path,1000)
        self.addCleanup(self.book.db.close)
        self.book.db.execute('CREATE TABLE technique_candidates(id TEXT PRIMARY KEY,first_at REAL,price REAL,status TEXT,detail TEXT)')
        self.book.db.commit()
        self.notifier=PaperNotifications(str(self.root/'notify.db'),{'techniques':self.path},lambda msg:self.messages.append(msg) or True,self.now)
        self.addCleanup(self.notifier.db.close)

    def add_candidate(self,at=None):
        with self.book.db:
            self.book.db.execute('INSERT INTO technique_candidates VALUES(?,?,?,?,?)',('event-1',at or self.now,100.,'watch',json.dumps({'event':{'strategy':'box_retest_5m','direction':1}})))

    def test_candidate_is_not_a_trade_and_deduplicates_across_restarts(self):
        self.add_candidate();self.book.sample(self.now,100)
        before=Path(self.path).read_bytes()
        self.notifier.scan(self.now);self.assertTrue(self.notifier.deliver(self.now))
        self.assertIn('아직 모의 진입 아님',self.messages[0]);self.assertIn('실전 진입 금지',self.messages[0])
        other=PaperNotifications(str(self.root/'notify.db'),{'techniques':self.path},self.messages.append,self.now+60)
        self.addCleanup(other.db.close);other.scan(self.now+60);other.deliver(self.now+60)
        self.assertEqual(len(self.messages),1)
        self.assertEqual(before,Path(self.path).read_bytes())

    def test_open_close_and_tp1_are_hypothetical(self):
        p=dict(price=100.,stop=98.,target1=103.,target2=105.,quantity_btc=1.,net_loss=2.2,direction=1,strategy='box_retest_5m')
        self.book.add('event1',p,self.now)
        self.notifier.scan(self.now);self.notifier.deliver(self.now)
        self.assertIn('모의 진입',self.messages[-1])
        self.book.observe(self.now+60,103.);self.notifier.scan(self.now+60);self.notifier.deliver(self.now+60)
        self.assertIn('최초 도달시각 미기록',self.messages[-1])
        self.book.observe(self.now+120,105.);self.notifier.scan(self.now+120);self.notifier.deliver(self.now+120)
        self.assertIn('모의 종료',self.messages[-1]);self.assertIn('비용 후',self.messages[-1])
        self.assertEqual(sum('모의 진입' in x for x in self.messages),1)

    def test_gap_is_excluded_not_profit(self):
        p=dict(price=100.,stop=98.,target1=103.,target2=105.,quantity_btc=1.,net_loss=2.2,direction=1,strategy='box_retest_5m')
        self.book.add('gap',p,self.now);self.book.observe(self.now+180,105.)
        self.notifier.scan(self.now+180);self.notifier.deliver(self.now+180)
        self.assertIn('성과 제외',self.messages[-1])

    def test_old_history_is_not_replayed_as_new(self):
        self.add_candidate(self.now-600)
        self.notifier.scan(self.now);self.notifier.deliver(self.now)
        self.assertNotIn('후보 ·',self.messages[-1])

    def test_failure_reserved_before_send_never_ambiguous_retry(self):
        self.add_candidate();self.notifier.sender=lambda _:False
        self.notifier.scan(self.now);self.assertFalse(self.notifier.deliver(self.now))
        self.assertTrue(self.notifier.db.execute("SELECT 1 FROM events WHERE delivery='failed_or_ambiguous'").fetchone())
        self.notifier.sender=lambda _:self.fail('duplicate retry')
        self.notifier.scan(self.now+60);self.assertFalse(self.notifier.deliver(self.now+60))

    def test_missing_source_progress_is_not_an_entry(self):
        self.notifier.sources={'techniques':str(self.root/'missing.db')}
        self.notifier.scan(self.now);self.notifier.deliver(self.now)
        self.assertIn('미준비',self.messages[-1]);self.assertFalse((self.root/'missing.db').exists())
        self.assertNotIn('모의 진입 ·',self.messages[-1])

    def test_live_gates_and_study_rules_unchanged(self):
        # 2026-11-24: sealed 1m flat-context override and one post-stop breakout
        # retry are intentional capture-mode changes; covered by
        # test_lbank_sealed_breakout. Monetary sizing and research accounting
        # are unchanged. Fingerprints below pin this explicitly reviewed revision.
        # 2026-11-22 three-route revision: explicitly distinguish breakout,
        # continuation and pullback candidates; unchanged monetary/context,
        # RSI and two-stage confirmation functions remain fingerprint-guarded.
        # Explicit 2026-11-22 capture-mode extension: classify adds a
        # completed-1m fast-resumption candidate but still runs unchanged
        # assess_candidate, calculate_plan, confirm_watch, alert_gate and record_alert.
        # Frozen source guard: three intentionally changed entry functions now include
        # the 2026-10-24 opt-in comparison policy; legacy behavior is also covered
        # by entry/refinement and incident replay regressions. Notification gates,
        # research accounting and default activation remain unchanged.
        # confirm_watch deliberately carries frozen quote-crossing evidence;
        # its new behavior is covered by entry reassessment/freshness tests.
        # 2026-12-01: opt-in structure-first targets and early reclaim route;
        # the reviewed changed functions are pinned; money and delivery gates remain pinned.
        # 2026-12-02: RSI-veto counterfactual logs a hypothetical cost/target plan,
        # without approving a watch or confirmation; delivery, RSI direction and risk
        # thresholds are unchanged. The shadow regression tests below enforce this.
        expected={'calculate_plan': 'c6bd6adbe48a75b08be8a8e8df7ce82260e2899847891b03310dea6ee4c039d0', 'classify': '572e022298efafb9d96f2b92602a7c05f16ea50ae59851cea28ba89fdc2a1bc5', 'assess_candidate': '6b64709a57b1cabe92413a8e3c39a39e8c81aa30c7585d809b223b53b958879b', 'alert_gate': '7acc5aea139cc7239616caf74e48fb7bdad06e79ec608afac8c0b64c3b9ed48b', 'record_alert': '7b0ddd57e17180fc5228cfc5aeb7dcb65777644aeadb919e514da800610cb300', 'confirm_watch': 'aa57555bee9fde89332727d8046244d4de2501a3da28594620235b9cd888dff8'}
        src=Path('lbank_futures_monitor.py').read_text()
        current={n.name:hashlib.sha256(ast.get_source_segment(src,n).encode()).hexdigest()
                 for n in ast.parse(src).body
                 if isinstance(n,ast.FunctionDef) and n.name in expected}
        self.assertEqual(expected,current)
        # 2026-10-23: only PerformanceBook startup cleanup changed: close the
        # connection if schema initialization fails. Accounting rules unchanged.
        files={'lbank_public_techniques.py': 'c9ff5a3f2bd6a72651b878b372385796c094300544b56ce4b3740bc108928b61', 'lbank_rsi_divergence.py': '602a4faae7cff60ecb33cc0fd21ae20953e69e4b89acc2bba62979c49737f269', 'lbank_performance.py': '8386b38bda3d4bfd93a6efb6490efb482ef69077706e553ebff4e3ba687ff7be'}
        for f,sha in files.items():self.assertEqual(hashlib.sha256(Path(f).read_bytes()).hexdigest(),sha)



class RsiVetoCounterfactualTests(unittest.TestCase):
    def test_rsi_veto_remains_a_veto_for_both_directions(self):
        from unittest.mock import patch
        import lbank_futures_monitor as monitor
        hypothetical = dict(price=100., stop=101., target1=98.,
                            target2=97., rr1=1.6, rr2=2.5)
        for direction in (1, -1):
            with self.subTest(direction=direction):
                state = dict(quote=100., last5_start=300,
                             minute_bars=[dict(start=540)],
                             rsi5=dict(rsi=[50., 50.-direction]))
                setup = dict(strategy="breakout", level=100.)
                diagnostics = {}
                with patch.object(monitor, "ENTRY_REFINEMENT_MODE", "capture"), \
                     patch.object(monitor, "native_context_gate", return_value=(True, "ok", {})), \
                     patch.object(monitor, "calculate_plan", return_value=hypothetical) as planner:
                    result = monitor.assess_candidate([100.]*60, direction, setup,
                                                      native_state=state, diagnostics=diagnostics)
                self.assertIsNone(result)
                self.assertEqual(diagnostics["reason"], "rsi_direction")
                evidence = diagnostics["rsi_veto_counterfactual"]
                self.assertFalse(evidence["approval"])
                self.assertFalse(evidence["outcome_verified"])
                self.assertTrue(evidence["live_gate_unchanged"])
                self.assertTrue(evidence["risk_plan_available"])
                self.assertEqual(evidence["risk_plan"], hypothetical)
                planner.assert_called_once_with([100.]*60, direction, setup=setup,
                                                native_state=state, record_barrier_audit=False)

    def test_shadow_is_capture_only_and_fail_closed(self):
        from unittest.mock import patch
        import lbank_futures_monitor as monitor
        state = dict(quote=100., last5_start=300,
                     minute_bars=[dict(start=540)], rsi5=dict(rsi=[50., 51.]))
        reason = "5m_rsi_direction_mismatch_or_flat"
        setup = dict(strategy="breakout")
        with patch.object(monitor, "ENTRY_REFINEMENT_MODE", "legacy"), \
             patch.object(monitor, "calculate_plan") as planner:
            self.assertIsNone(monitor.rsi_rejection_shadow([100.]*60, -1, setup,
                                                          state, reason, "watch"))
            planner.assert_not_called()
        with patch.object(monitor, "ENTRY_REFINEMENT_MODE", "capture"), \
             patch.object(monitor, "calculate_plan", side_effect=RuntimeError):
            self.assertIsNone(monitor.rsi_rejection_shadow([100.]*60, -1, setup,
                                                          state, reason, "confirm"))
        with patch.object(monitor, "ENTRY_REFINEMENT_MODE", "capture"), \
             patch.object(monitor, "calculate_plan", return_value=None):
            evidence = monitor.rsi_rejection_shadow([100.]*60, -1, setup,
                                                   state, reason, "confirm")
            self.assertFalse(evidence["approval"])
            self.assertFalse(evidence["risk_plan_available"])


if __name__=='__main__':unittest.main()
