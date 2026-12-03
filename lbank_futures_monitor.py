"""LBank BTCUSDT perpetual-only public price observation monitor.

Never creates orders or reads private LBank accounts. CCXT routes fetch_ohlcv
to SPOT. Live entries use native closed 1m candle closes with a separate current entry quote.
5m RSI and 15m context use complete native candles; no ticker-history fallback.
Ticker observations remain for fast risk monitoring and hypothetical accounting.
"""
import json
import hashlib
import logging
import math
import os
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime, timezone, timedelta

import ccxt
from lbank_signal_risk import SignalRiskTracker, format_risk_alert, format_target_alert, format_target2_alert
from lbank_telegram_positions import PositionState, TelegramBot, format_position_target_alert, format_position_management
from lbank_sample_store import load_snapshots, save_snapshots
from lbank_structure_patterns import detect_structure, detect_structures, confirm_structure
from lbank_sampled_context import sampled_context_gate
from lbank_rsi_research import ResearchTracker, NeutralExitStudy, neutral_stall
from lbank_rsi_plateau import consolidation_reversal_resume
from lbank_macro_monitor import MacroMonitor
from lbank_orderbook_shadow import OrderBookShadowThread
from lbank_notification_schedule import is_quiet_new_entry_time, quiet_hours_enabled
from lbank_compact_alert import format_compact_entry_alert
from lbank_telegram_transport import TelegramTransport
from lbank_performance import PerformanceBook
from lbank_operational_health import (JournalRecovery, OperationalNotices,
                                      StorageReserve, blocked_diagnostic)
from lbank_native_candles import NativeCandleThread
from lbank_native_entry import NativeEntryFeed, native_context_gate, SOURCE as NATIVE_SOURCE
from lbank_trend_route import rank_entry_routes
from lbank_integrated_shadow import IntegratedShadow
from lbank_rsi_forward import RsiForwardAudit
from lbank_trend_early_notice import trend_onset_preview, record_delivered_preview
from lbank_fast_resumption import detect_fast_resumption
from lbank_trend_runner import format_runner_alert, POLICY_VERSION, atr_wilder
from lbank_entry_quality import (confirmation_quality, direction_priority, confirmed_pivot_barriers,
                                 observed_target_room, POLICY as ENTRY_QUALITY_POLICY)
from lbank_entry_priority import ranked_entry_evidence, POLICY as ENTRY_PRIORITY_POLICY
from lbank_barrier_audit import BarrierAudit
from lbank_resistance_pressure import PressureObserver
from lbank_signal_thesis import attach_thesis, POLICY as FOLLOWUP_POLICY
from lbank_profit_protection import new_policy, format_notice as format_profit_notice, POLICY as PROFIT_POLICY
from lbank_rsi_divergence import annotate as annotate_rsi_context, DivergenceStudy
from lbank_market_context import MarketContextThread, annotate as annotate_market_context
from lbank_public_techniques import TechniqueStudy, annotate as annotate_public_techniques
from lbank_entry_timing import (completed_key, setup_evidence, confirmation_evidence,
                               POLICY as ENTRY_TIMING_POLICY)
from lbank_entry_reassessment import QuoteDeviation, completed_breakout_watch, crossed_completed_level
from lbank_entry_replay_audit import audit_recent as audit_recent_entry
from lbank_paper_notifications import PaperNotificationThread
from lbank_breakout_freshness import (evidence as breakout_evidence,
    confirmation_allowed as breakout_confirmation_allowed, POLICY as BREAKOUT_CONFIRMATION_POLICY,
    REJECT_REASON as BREAKOUT_CONFIRMATION_REJECT)
from lbank_entry_refinement import MODES as ENTRY_REFINEMENT_MODES, local_stop_floor, pullback_floor
from lbank_capture_risk_guard import entry_guard as capture_entry_guard, POLICY as CAPTURE_GUARD_POLICY
from lbank_sealed_breakout import (sealed_breakout, arm_stopped_retry,
    stopped_retry_allowed, record_retry_state, POLICY as SEALED_BREAKOUT_POLICY)

from lbank_structure_first_entry import (structural_targets, rr_tier,
    confirmation_age, incident_guard, POLICY as STRUCTURAL_TARGET_POLICY)

ENTRY_REFINEMENT_MODE = os.getenv('LBANK_ENTRY_REFINEMENT_MODE', 'legacy')
STRUCTURE_FIRST_ENABLED = os.getenv("LBANK_STRUCTURE_FIRST_ENABLED", "false").lower() == "true"

def structure_first_active():
    return STRUCTURE_FIRST_ENABLED and ENTRY_REFINEMENT_MODE == "capture"
if ENTRY_REFINEMENT_MODE not in ENTRY_REFINEMENT_MODES:
    raise ValueError('Unknown LBANK_ENTRY_REFINEMENT_MODE')

LOG = logging.getLogger("lbank_monitor")
BARRIER_AUDIT = BarrierAudit()  # Read-only shadow, never changes permissions.
TELEGRAM_DELIVERY = TelegramTransport()
SYMBOL = "BTC/USDT:USDT"
POLL = max(30, int(os.getenv("LBANK_POLL_SECONDS", "60")))
RISK_POLL = max(10, min(POLL, int(os.getenv("LBANK_RISK_POLL_SECONDS", "15"))))
COOLDOWN = max(2700, int(os.getenv("LBANK_ALERT_COOLDOWN_SECONDS", "2700")))
REVERSAL_COOLDOWN = 5400
MAX_DAILY_ALERTS = 8
STARTUP_RETRY = 300
STARTUP_TEST_ENABLED = os.getenv("LBANK_STARTUP_TEST_ENABLED", "false").lower() == "true"
ENTRY_CONFIRM_MAX_AGE_SECONDS = 240
ENTRY_MAX_CHASE_PCT = 0.0010
RUNNER_ENABLED = os.getenv("LBANK_TREND_RUNNER_ENABLED", "true").lower() == "true"
DAILY_GOAL_PCT = 7.0  # Reporting objective only; never an entry/size/exit trigger.

MAX_AGE_MS = 180_000
# Configured values are estimates, not authenticated account fee/risk records.
MAKER_FEE = 0.0002  # 0.02% if the LIMIT order actually adds liquidity
TAKER_FEE = 0.0006  # 0.06% for an immediately executed order
STOP_SLIPPAGE = 0.0002  # estimated adverse slippage 0.02% when stop executes
# User's manual entry can cross the spread, and conditional LBank TP/SL close at
# MARKET; use conservative Taker on BOTH legs. Passive limit orders may cost less.
# Actual personal fee tier, funding and slippage must be checked in fill history.
FUNDING_BUFFER = 0.0001  # Hypothetical 0.01% adverse funding reserve; actual rate varies
REF_BALANCE = float(os.getenv("LBANK_REFERENCE_BALANCE_USDT", "958"))
RISK_FRACTION = float(os.getenv("LBANK_RISK_PER_TRADE_PCT", "0.5")) / 100
LEVERAGE = float(os.getenv("LBANK_REFERENCE_LEVERAGE", "30"))
MAX_MARGIN_FRACTION = float(os.getenv("LBANK_MAX_MARGIN_PCT", "15")) / 100
MIN_NET_RR = 1.5
MIN_SAMPLES = 60
SAMPLE_STORE_PATH = os.getenv("LBANK_SAMPLE_STORE_PATH", "/data/lbank_price_samples.json")
if not (0 < REF_BALANCE <= 1000000 and 0 < RISK_FRACTION <= 0.01 and
        1 <= LEVERAGE <= 50 and 0 < MAX_MARGIN_FRACTION <= 0.15):
    raise ValueError("Unsafe risk configuration: check balance, max 1% risk and max 50x")


def ema(values, period):
    alpha = 2 / (period + 1)
    current = values[0]
    result = []
    for value in values:
        current = alpha * value + (1 - alpha) * current
        result.append(current)
    return result


def rsi(values, period=14):
    changes = [values[i] - values[i-1] for i in range(1, len(values))]
    ups = [max(0, x) for x in changes]
    downs = [max(0, -x) for x in changes]
    up = sum(ups[:period]) / period
    down = sum(downs[:period]) / period
    for u, d in zip(ups[period:], downs[period:]):
        up = (up * (period - 1) + u) / period
        down = (down * (period - 1) + d) / period
    return 100 if down == 0 else 100 - 100 / (1 + up / down)



def sampled_five_minute_rsi(observations):
    """RSI(14) from COMPLETED 5-minute buckets of LBank perpetual ticker samples.

    This is NOT authentic exchange OHLCV RSI. Require timestamp continuity,
    a late-in-bucket quote and a fully closed final bucket. Never mix spot data.
    Missing or stale buckets cause entry alerts to fail closed.
    """
    if len(observations) < 85:
        return None
    final_bucket = int(observations[-1][0] // 300) - 1
    closes_by_bucket = {}
    for timestamp, price in observations:
        bucket = int(timestamp // 300)
        if bucket <= final_bucket and timestamp - bucket * 300 >= 210:
            closes_by_bucket[bucket] = float(price)
    buckets = sorted(closes_by_bucket)[-60:]
    if (len(buckets) < 20 or buckets[-1] != final_bucket or
            any(buckets[i] != buckets[i - 1] + 1 for i in range(1, len(buckets)))):
        return None
    closes = [closes_by_bucket[b] for b in buckets]
    rsi_values = [rsi(closes[:i], 14) for i in range(15, len(closes) + 1)]
    return {"closes": closes, "rsi": rsi_values}



def confirmed_sampled_5m_oversold_rebound(observations):
    """Wait for a genuinely turning 5m *ticker-sampled* RSI, not a touch of 30.

    Designed for range-support LONG entries only; do not present as real
    exchange OHLCV RSI. Require two consecutive COMPLETE 5m RSI improvements
    and higher sampled closes after a confirmed RSI <= 30 in recent history.
    Heuristic thresholds must be validated prospectively, not assumed 95%.
    """
    state = sampled_five_minute_rsi(observations)
    if state is None:
        return False, "5m_oversold_data_unavailable", None
    values, closes = state["rsi"], state["closes"]
    current = values[-1]
    if len(values) < 14 or len(closes) < 20:
        return False, "5m_oversold_history_insufficient", current
    past_oversold = [i for i in range(max(0, len(values) - 12), len(values) - 2)
                     if values[i] <= 30]
    if not past_oversold:
        return False, "5m_oversold_not_observed", current
    if current <= 30:
        return False, "5m_oversold_still_falling_or_unrecovered", current
    if current >= 60:
        return False, "5m_oversold_rebound_already_extended", current
    if not (values[-1] > values[-2] > values[-3] and
            values[-1] - values[-3] >= 3.0):
        return False, "5m_rsi_two_completed_rises_missing", current
    if not (closes[-1] > closes[-2] > closes[-3] and
            closes[-1] >= min(closes[-6:]) * 1.0008):
        return False, "5m_price_two_completed_rebound_closes_missing", current
    return True, "5m_sampled_oversold_rebound_confirmed", current


def confirmed_sampled_5m_overbought_rejection(observations):
    """Overbought first, THEN two completed sampled 5m RSI and price declines.

    Range-resistance SHORT only. LBank perpetual ticker-derived closes are NOT
    real OHLCV bars; require a recent RSI >=70, confirmed weakening on two
    completed buckets and price rejection. No one-bar top picking.
    """
    state = sampled_five_minute_rsi(observations)
    if state is None:
        return False, "5m_overbought_data_unavailable", None
    values, closes = state["rsi"], state["closes"]
    current = values[-1]
    if len(values) < 14 or len(closes) < 20:
        return False, "5m_overbought_history_insufficient", current
    observed = [i for i in range(max(0, len(values) - 12), len(values) - 2)
                if values[i] >= 70]
    if not observed:
        return False, "5m_overbought_not_observed", current
    if current >= 70:
        return False, "5m_overbought_still_rising_or_not_rejected", current
    # Below 50 may already be late in a strong downside impulse.
    if current < 50:
        return False, "5m_overbought_rejection_already_extended", current
    if not (values[-1] < values[-2] < values[-3] and
            values[-3] - values[-1] >= 3.0):
        return False, "5m_rsi_two_completed_falls_missing", current
    if not (closes[-1] < closes[-2] < closes[-3] and
            closes[-1] <= max(closes[-6:]) * (1 - .0008)):
        return False, "5m_price_two_completed_rejection_closes_missing", current
    return True, "5m_sampled_overbought_rejection_confirmed", current


def confirmed_sampled_5m_plateau_resume(observations, direction):
    """Alternative: 1st completed RSI turn, sideways pause, later confirmed breakout."""
    state = sampled_five_minute_rsi(observations)
    if state is None:
        return False, "5m_plateau_data_unavailable", None
    ok, reason = consolidation_reversal_resume(
        state["closes"], state["rsi"], direction)
    return ok, reason, state["rsi"][-1]


def extreme_5m_rsi_entry_gate(observations, direction):
    """LEGACY SHADOW RESEARCH: extreme reversal paths (NOT a live entry gate).

    A) two consecutive higher/lower completed RSI + sampled price closes, OR
    B) one first turn, 1-12 closed plateau buckets, then RSI + close breakout.
    Sideways alone is never an entry. Ticker samples, NOT genuine 5m OHLCV.
    """
    if direction == 1:
        direct = confirmed_sampled_5m_oversold_rebound(observations)
    elif direction == -1:
        direct = confirmed_sampled_5m_overbought_rejection(observations)
    else:
        return False, "invalid_direction", None
    if direct[0]:
        return direct
    delayed = confirmed_sampled_5m_plateau_resume(observations, direction)
    return delayed if delayed[0] else direct


def five_minute_rsi_entry_gate(observations, direction, setup=None, native_state=None):
    """Direction only; native closed 5m RSI in live mode, legacy samples in replay.

    No absolute RSI threshold or extreme-history veto is imposed.
    """
    if direction not in (1, -1):
        return False, "invalid_direction", None
    state = (native_state["rsi5"] if native_state is not None
             else sampled_five_minute_rsi(observations))
    if state is None or len(state["rsi"]) < 2:
        return False, "5m_rsi_direction_data_unavailable", None
    previous, current = state["rsi"][-2:]
    if direction * (current - previous) <= 0:
        return False, "5m_rsi_direction_mismatch_or_flat", current
    return True, "5m_rsi_direction_aligned", current


def fast_sample_rsi_gate(prices, direction):
    """Legacy research diagnostic ONLY: no longer called by live entry gates.

    Absolute fast-RSI 35/70 thresholds must not block a live LONG/SHORT.
    Only completed ticker-sampled 5-minute RSI *direction* is checked live.
    """
    strength = rsi(prices)
    if direction == -1 and strength <= 35:
        return False, "fast_rsi_short_oversold", strength
    if direction == 1 and strength >= 70:
        return False, "fast_rsi_long_overbought", strength
    return True, "fast_rsi_ok", strength


def telegram(message):
    """Common, audited Telegram delivery; avoids logging credentials/messages.

    Caller-side acknowledgement/retry remains authoritative: ambiguous timeouts
    are never immediately resent as potentially duplicate entry alerts.
    """
    return TELEGRAM_DELIVERY.send(message)


def get_perpetual_snapshot(exchange):
    ticker = exchange.fetch_ticker(SYMBOL)
    if not ticker or ticker.get("symbol") != SYMBOL:
        raise ValueError("LBank returned wrong futures ticker symbol")
    price = float(ticker["last"])
    if not (math.isfinite(price) and price > 0):
        raise ValueError("LBank returned invalid contract last price")
    timestamp = ticker.get("timestamp")
    if timestamp and abs(int(time.time() * 1000) - int(timestamp)) > MAX_AGE_MS:
        raise ValueError("Stale LBank perpetual ticker")
    return price, ticker.get("percentage")


def net_pnl_per_btc(direction, entry, exit_price, *, exit_kind="stop"):
    """Linear USDT PnL per BTC, conservative Taker entry and Taker exit.

    Market-triggered TP/SL orders can slip; stop slippage is only a model
    estimate. No actual executions, personalized fees or funding are available.
    """
    if exit_kind not in ("stop", "take_profit"):
        raise ValueError("exit_kind must be stop or take_profit")
    actual_entry = entry
    actual_exit = (exit_price * (1 - direction * STOP_SLIPPAGE)
                   if exit_kind == "stop" else exit_price)
    gross = direction * (actual_exit - actual_entry)
    fees = actual_entry * TAKER_FEE + actual_exit * TAKER_FEE
    reserve = entry * FUNDING_BUFFER
    return gross - fees - reserve

def minimum_net_rr_target(direction, entry, unit_loss, ratio):
    """Solve for price needed to achieve a specific NET R:R, not forecast."""
    low, high = 0.0, entry * 0.05
    target_net = unit_loss * ratio
    if net_pnl_per_btc(direction, entry, entry + direction * high, exit_kind="take_profit") < target_net:
        return None
    for _ in range(55):
        mid = (low + high) / 2
        if net_pnl_per_btc(direction, entry, entry + direction * mid, exit_kind="take_profit") < target_net:
            low = mid
        else:
            high = mid
    return entry + direction * high


def native_entry_geometry(native_state, strategy=None):
    """Volatility-scaled lower stop bound, not a substitute for swing anchors.

Default: 1.5 completed 5m ATR, with a 0.05% noise floor. The opt-in research
structure_cost uses 1m ATR for breakout/pullback only. Capture uses the larger
of 2 completed 1m ATR and 1 completed 5m ATR. Range geometry stays original.
The actual stop remains
beyond the structural extreme plus its existing buffer, and never exceeds
the existing 0.60% distance/risk/margin caps. No missing-data fallback.
The range lower width is the necessary cost-aware minimum TP1 distance,
not the old unconditional 0.60%. Real remaining room is checked in the plan.
"""
    try:
        curr = float(native_state["quote"])
        atr = atr_wilder(native_state["five_bars"])
        if not (math.isfinite(curr) and curr > 0 and atr is not None
                and math.isfinite(atr) and atr > 0):
            return None
        floor = max(.0005, 1.5 * atr / curr)
        local = None
        if ENTRY_REFINEMENT_MODE != 'legacy' and strategy in ('breakout', 'trend_retest'):
            local = local_stop_floor(native_state, floor,
                                     timeframe_noise=ENTRY_REFINEMENT_MODE == 'capture')
            if local is None:
                return None
            floor = local['floor']
        targets = []
        for direction in (1, -1):
            loss = -net_pnl_per_btc(direction, curr, curr*(1-direction*floor))
            target = minimum_net_rr_target(direction, curr, loss, MIN_NET_RR)
            if target is None:
                return None
            targets.append(abs(target-curr)/curr)
        result = {"atr5": atr, "stop_floor_fraction": floor,
                "minimum_target_fraction": max(targets),
                "min_range_fraction": max(targets)+.00015}
        if local is not None:
            result.update(atr1=local['atr1'], stop_floor_basis=local['basis'],
                          refinement_mode=ENTRY_REFINEMENT_MODE)
        return result
    except (KeyError, TypeError, ValueError, OverflowError):
        return None



def trend_retest_momentum_gate(prices, direction):
    """Reject a flat/weak local retest in *both* directional horizons.

    Only strategy='trend_retest' uses this gate, at both initial watch and
    second-stage confirmation. Thresholds are on SAMPLE-PRICE momentum,
    NOT RSI values, true 5m candles or exchange volume. Both horizons must
    be weak to reject; a strong 5m impulse OR 15m follow-through permits
    standard structural/cost/risk checks to continue.
    """
    if direction not in (-1, 1) or len(prices) < 16 or prices[-1] <= 0:
        return False, "invalid_retest_momentum_data", 0., 0.
    curr = float(prices[-1])
    if min(prices[-6], prices[-16]) <= 0:
        return False, "invalid_retest_momentum_data", 0., 0.
    momentum5 = direction * (curr / prices[-6] - 1) * 100
    momentum15 = direction * (curr / prices[-16] - 1) * 100
    # Tiny floating-point rounding at exactly 0.10%/0.08% is not a veto.
    if momentum5 < .10 - 1e-10 and momentum15 < .08 - 1e-10:
        return False, "weak_retest_momentum_both_horizons", momentum5, momentum15
    return True, "retest_momentum_confirmed", momentum5, momentum15


def calculate_plan(prices, direction, setup=None, native_state=None, *, record_barrier_audit=True):
    """Cost-aware hypothetical levels with optional structure-anchored stop."""
    setup = setup or {"strategy": "breakout"}
    strategy = setup.get("strategy", "breakout")
    if len(prices) < MIN_SAMPLES:
        return None
    curr = native_state["quote"] if native_state is not None else prices[-1]
    geometry = native_entry_geometry(native_state, strategy) if native_state is not None else None
    if native_state is not None and geometry is None:
        return None
    ranked = (ranked_entry_evidence(native_state,direction,curr)
              if native_state is not None else None)
    strict = structure_first_active() and native_state is not None
    if strict and (not ranked or not ranked['ready'] or ranked['extension_atr'] > 1.5):
        LOG.info("STRUCTURE_FIRST_REJECT reason=late_or_unverified_extension direction=%s price=%.1f evidence=%s",
                 direction,curr,json.dumps(ranked,sort_keys=True))
        return None
    if ranked and ranked['ready'] and not ranked['location_ok']:
        LOG.info("PLAN REJECT reason=entry_extended_from_native_ema strategy=%s direction=%s "
                 "price=%.1f extension_atr=%.3f limit_atr=%.1f",
                 strategy,direction,curr,ranked['extension_atr'],ranked['max_extension_atr'])
        return None
    if (ranked and ranked['ready'] and strategy == 'trend_retest'
            and direction*(curr-setup['structure_anchor']) > ranked['max_extension_atr']*ranked['atr5']):
        LOG.info("PLAN REJECT reason=retest_recovery_already_extended strategy=%s direction=%s price=%.1f",
                 strategy,direction,curr)
        return None
    momentum5 = (curr / prices[-6] - 1) * 100
    momentum15 = (curr / prices[-16] - 1) * 100
    strength = rsi(prices)
    if strategy == "breakout":
        local = prices[-9:-1]
        if native_state is not None:
            key = "low" if direction == 1 else "high"
            local = [bar[key] for bar in native_state["minute_bars"][-8:]]
        minimum_stop = geometry["stop_floor_fraction"] if geometry else .0025
        stop = (min(curr * (1 - minimum_stop), min(local) * (1 - .0003))
                if direction == 1 else
                max(curr * (1 + minimum_stop), max(local) * (1 + .0003)))
    else:
        anchor = setup["structure_anchor"]
        minimum_stop = geometry["stop_floor_fraction"] if geometry else .0012
        stop = (min(curr * (1 - minimum_stop), anchor - curr * .0002)
                if direction == 1 else
                max(curr * (1 + minimum_stop), anchor + curr * .0002))
    stop_distance = abs(curr - stop) / curr
    if not (minimum_stop - 1e-10 <= stop_distance <= .0060):
        LOG.info("PLAN REJECT reason=stop_distance strategy=%s direction=%s price=%.1f stop=%.1f dist_pct=%.3f min_pct=%.3f max_pct=0.600",
                 strategy, direction, curr, stop, stop_distance * 100, minimum_stop * 100)
        return None
    unit_loss = -net_pnl_per_btc(direction, curr, stop)
    if unit_loss <= 0:
        return None
    if not strict:
        t1 = minimum_net_rr_target(direction, curr, unit_loss, MIN_NET_RR)
        t2 = minimum_net_rr_target(direction, curr, unit_loss, 2.5)
        if t1 is None or t2 is None or t1 <= 0 or t2 <= 0:
            return None
        if native_state is not None:
            ranked = ranked_entry_evidence(native_state,direction,curr,t1)
    # A bounded ATR alternative is available only under aligned larger
    # direction; neither past range nor ATR is a target-reachability forecast.
    observed_range = max(prices[-60:]) - min(prices[-60:])
    if native_state is not None:
        bars = native_state["minute_bars"][-60:]
        observed_range = max(b["high"] for b in bars) - min(b["low"] for b in bars)
    if strict:
        barriers = [b["price"] for b in confirmed_pivot_barriers(native_state["five_bars"], direction, curr)]
        if setup.get("barrier") is not None:
            barriers.append(float(setup["barrier"]))
        targets = structural_targets(direction,curr,barriers,geometry["atr5"],observed_range)
        if targets is None:
            LOG.info("STRUCTURE_FIRST_REJECT reason=no_verified_target direction=%s price=%.1f",direction,curr)
            return None
        t1,t2 = targets
        ratio = net_pnl_per_btc(direction,curr,t1,exit_kind="take_profit") / unit_loss
        tier = rr_tier(ratio)
        LOG.info("STRUCTURE_FIRST_CANDIDATE %s",json.dumps(dict(direction=direction,entry=curr,
                 stop=stop,target1=t1,target2=t2,rr1=ratio,tier=tier,policy=STRUCTURAL_TARGET_POLICY),sort_keys=True))
        if tier not in ("flexible","standard"):
            return None
        ranked = ranked_entry_evidence(native_state,direction,curr,t1)
        if not ranked["ready"]:
            return None
    if abs(t1 - curr) > 1.5 * observed_range and not (ranked and ranked['atr_target_exception']):
        LOG.info("PLAN REJECT reason=target_outside_observed_range strategy=%s direction=%s price=%.1f target1=%.1f observed_range=%.1f",
                 strategy, direction, curr, t1, observed_range)
        return None
    if abs(t1-curr) > 1.5*observed_range and ranked:
        ranked['overrides'].append('historical_range_within_6atr')
    barrier = setup.get("barrier")
    if barrier is not None and direction * (barrier - t1) < curr * .00015:
        LOG.info("PLAN REJECT reason=target_barrier_conflict strategy=%s direction=%s price=%.1f target1=%.1f barrier=%.1f",
                 strategy, direction, curr, t1, barrier)
        return None
    native_target_room = None
    if native_state is not None:
        native_target_room = observed_target_room(native_state['five_bars'], direction, curr, t1)
        if strict and native_target_room['target_room'] != 'clear':
            LOG.info("STRUCTURE_FIRST_REJECT reason=unverified_target_room direction=%s price=%.1f room=%s",
                     direction,curr,native_target_room['target_room'])
            return None
        if (native_target_room['target_room'] == 'conflict'
                and not ranked['may_override_single_pivots']):
            # Follow rejected plans without changing the original hard veto.
            if record_barrier_audit and ENTRY_REFINEMENT_MODE == 'capture':
                try:
                    audit = BARRIER_AUDIT.record(
                        native_state, direction, strategy, curr, stop, t1,
                        native_target_room['observed_barrier'])
                    if audit is not None:
                        LOG.info("TARGET_BARRIER_REJECTION_TRACKED %s",
                                 json.dumps(audit, sort_keys=True))
                except Exception as exc:
                    LOG.warning("TARGET_BARRIER_SHADOW_FAILED exception=%s "
                                "live_gates_unchanged=true", type(exc).__name__)
            LOG.info("PLAN REJECT reason=native_target_barrier_conflict strategy=%s direction=%s "
                     "price=%.1f target1=%.1f barrier=%.1f",
                     strategy, direction, curr, t1, native_target_room['observed_barrier'])
            return None
        if native_target_room['target_room'] == 'conflict':
            ranked['overrides'].append('single_pivots_under_aligned_15m_5m')
    permitted_loss = REF_BALANCE * RISK_FRACTION
    effective_entry = curr
    raw_qty = min(permitted_loss / unit_loss,
                  REF_BALANCE * MAX_MARGIN_FRACTION * LEVERAGE / effective_entry)
    # Displayed entry margin is a conservative cent-rounded amount in USDT.
    # Rounding DOWN avoids asking the user to deposit more than the modeled cap.
    # This is still only an estimate: live venue contract steps are unverified.
    margin = math.floor(raw_qty * effective_entry / LEVERAGE * 100) / 100
    qty = margin * LEVERAGE / effective_entry
    if qty <= 0:
        return None
    net_loss = -qty * net_pnl_per_btc(direction, curr, stop)
    net_gain1 = qty * net_pnl_per_btc(direction, curr, t1, exit_kind="take_profit")
    net_gain2 = qty * net_pnl_per_btc(direction, curr, t2, exit_kind="take_profit")
    if net_loss <= 0 or net_gain1 / net_loss < MIN_NET_RR - 1e-7:
        return None
    # Alert risk fields always use the same reference balance, fee model and
    # position size that generated the displayed fee-inclusive loss.
    observed_abs_moves = sorted(abs(prices[i] / prices[i-1] - 1) * 100
                                for i in range(max(1, len(prices) - 59), len(prices)))
    one_min_p90 = observed_abs_moves[int(.90 * (len(observed_abs_moves) - 1))]
    return {
        "direction": direction, "side": "롱" if direction == 1 else "숏",
        "strategy": strategy, "level": setup.get("level"),
        "structure_anchor": setup.get("structure_anchor"),
        "barrier": setup.get("barrier"),
        "price": curr, "rsi": strength, "m5": momentum5, "m15": momentum15,
        "stop": stop, "target1": t1, "target2": t2,
        "margin": margin, "notional": qty * curr,
        "quantity_btc": qty, "reference_risk_budget": permitted_loss,
        "stop_distance_pct": stop_distance * 100,
        "sampled_1m_abs_move_p90_pct": one_min_p90,  # Legacy compatibility key.
        "one_minute_close_abs_move_p90_pct": one_min_p90,
        "net_loss": net_loss, "net_gain1": net_gain1, "net_gain2": net_gain2,
        "rr1": net_gain1 / net_loss, "rr2": net_gain2 / net_loss,
        "fee_roundtrip_est": qty * (effective_entry * TAKER_FEE + t1 * TAKER_FEE),
        "fee_stop_est": qty * (effective_entry * TAKER_FEE +
            stop * (1 - direction * STOP_SLIPPAGE) * TAKER_FEE),
        "maker_potential_savings": qty * (effective_entry + t1) * (TAKER_FEE - MAKER_FEE),
        "runner_enabled": bool(native_state is not None and RUNNER_ENABLED),
        "structural_target_policy": STRUCTURAL_TARGET_POLICY if strict else None,
        "rr_tier": rr_tier(net_gain1 / net_loss) if strict else None,
        "native_entry_geometry": geometry,
        "native_target_room": native_target_room,
        "entry_decision_priority": ranked,
        "sealed_breakout_evidence": (sealed_breakout(native_state, direction, setup.get("level"))
            if native_state is not None and ENTRY_REFINEMENT_MODE == "capture" and strategy == "breakout"
            else None),
    }


def quote_gap_observation(prices, native_state):
    """Observe fast quote/closed-minute divergence; NEVER approves an entry."""
    if not prices or not native_state or prices[-1] <= 0:
        return dict(available=False, formal_entry_gate_unchanged=True)
    relative = native_state["quote"] / prices[-1] - 1
    return dict(available=True, quote_vs_closed_minute_pct=round(100*relative,5),
        quote_gap_limit_pct=round(100*ENTRY_MAX_CHASE_PCT,5),
        exceeds_original_gate=abs(relative)>ENTRY_MAX_CHASE_PCT,
        observation_only=True, formal_entry_gate_unchanged=True)


def classify(prices, observations=None, diagnostics=None, native_state=None):
    """Evaluate strategies independently; rejected candidates cannot veto others.

    Existing structure priority is retained among same-direction qualified plans.
    Opposite qualified directions abstain instead of ranking by an invented score.
    The complete decision list is retained for opportunity-loss audits.
    """
    if len(prices) < MIN_SAMPLES:
        if diagnostics is not None:
            diagnostics.update(reason="insufficient_samples", candidates=[])
        return None
    route_snapshot = (rank_entry_routes(native_state)
                      if native_state is not None and ENTRY_REFINEMENT_MODE == 'capture'
                      else None)
    fast_resumption = (detect_fast_resumption(native_state, route_snapshot)
                       if route_snapshot is not None
                       else {"status": "disabled", "approval": False})
    if diagnostics is not None:
        diagnostics["fast_resumption"] = fast_resumption
    if native_state is not None:
        if abs(native_state["quote"] / prices[-1] - 1) > ENTRY_MAX_CHASE_PCT:
            if diagnostics is not None:
                diagnostics.update(reason="price_deviation", candidates=[])
            return None
        bars = native_state["minute_bars"]
        geometry = native_entry_geometry(native_state)
        if geometry is None:
            if diagnostics is not None:
                diagnostics.update(reason="native_volatility_unavailable", candidates=[])
            return None
        setup_diag = {}
        setups = detect_structures(prices, ema, rsi, bars=bars,
                                   min_range_fraction=geometry["min_range_fraction"],
                                   pullback_min_fraction=(pullback_floor(geometry['atr5'], native_state['quote'])
                                       if ENTRY_REFINEMENT_MODE == 'capture' else .0015),
                                   diagnostics=setup_diag)
        setup_diag.update(atr5=geometry["atr5"],
                          minimum_stop_pct=geometry["stop_floor_fraction"]*100,
                          minimum_target_pct=geometry["minimum_target_fraction"]*100,
                          range60_pct=(max(b["high"] for b in bars[-60:])-
                                       min(b["low"] for b in bars[-60:]))/native_state["quote"]*100)
        if ENTRY_REFINEMENT_MODE != 'legacy':
            setup_diag.update(entry_refinement_mode=ENTRY_REFINEMENT_MODE,
                legacy_minimum_fields_apply_to='range_rebound',
                continuation_geometry=native_entry_geometry(native_state, 'trend_retest'))
        if diagnostics is not None:
            diagnostics["market"] = setup_diag
        if route_snapshot is not None:
            # A pullback route must not mask a separate 1m continuation.
            for candidate in setups:
                candidate["entry_route"] = "pullback"
    else:
        first = detect_structure(prices, ema, rsi)
        setups = ([first] if first is not None else []) + detect_structures(prices, ema, rsi)
    fresh = breakout_evidence(prices, native_state, ema, adaptive=ENTRY_REFINEMENT_MODE == 'capture')
    if native_state is not None and diagnostics is not None:
        diagnostics["market"].update(
            **{k:fresh[k] for k in ('momentum5_pct','momentum15_pct','breakout_long','breakout_short')})
    if fresh['breakout_long']:
        setups.append({"direction": 1, "strategy": "breakout", "level": fresh['prior_high'],
                       "entry_route": "breakout"})
    if fresh['breakout_short']:
        setups.append({"direction": -1, "strategy": "breakout", "level": fresh['prior_low'],
                       "entry_route": "breakout"})
    # Independent route: a continuation may share the trend_retest planner
    # with pullback, yet has different 1m evidence and anchor. Do not collapse
    # either source before applying the same original risk/context screens.
    if (fast_resumption.get("status") == "candidate" or
            (structure_first_active() and fast_resumption.get("status") == "early_reclaim")):
        candidate = dict(fast_resumption["setup"], entry_route="continuation",
                         higher_timeframe_conflict=fast_resumption.get(
                             "higher_timeframe_conflict", False))
        setups.append(candidate)
    seen, decisions, qualified = set(), [], []
    for setup in setups:
        route = setup.get("entry_route", "pullback")
        key = (setup["strategy"], setup["direction"], route
               if ENTRY_REFINEMENT_MODE == 'capture' else "legacy")
        if key in seen:
            continue
        seen.add(key)
        detail = {}
        plan = assess_candidate(prices, setup["direction"], setup,
                                observations=observations, diagnostics=detail,
                                native_state=native_state)
        decisions.append({"strategy": key[0], "direction": key[1],
                          "route": route, "source": setup.get("source", "native_structure"),
                          "reason": detail.get("reason", "unknown"),
                          "higher_timeframe_conflict": bool(
                              setup.get("higher_timeframe_conflict", False))})
        if detail.get("rsi_veto_counterfactual") is not None:
            decisions[-1]["rsi_veto_counterfactual"] = detail["rsi_veto_counterfactual"]
        if plan is not None:
            if ENTRY_REFINEMENT_MODE == 'capture':
                plan["entry_route"] = route
                plan["route_source"] = setup.get("source", "native_structure")
                plan["higher_timeframe_conflict_observed"] = bool(
                    setup.get("higher_timeframe_conflict", False))
            qualified.append(plan)
    conflict = len({p["direction"] for p in qualified}) > 1
    reason = ("strategy_conflict" if conflict else "qualified" if qualified else
              decisions[0]["reason"] if decisions else "market_no_setup")
    if diagnostics is not None:
        diagnostics.update(reason=reason, candidates=decisions)
        if route_snapshot is not None:
            diagnostics["route_funnel"] = {
                "policy": "independent_three_route_screen_v1",
                "priority": route_snapshot.get("routes", []),
                "checks": {route: [d for d in decisions if d["route"] == route]
                           for route in ("breakout", "continuation", "pullback")},
                "candidate_counts": {route: sum(d["route"] == route for d in decisions)
                                     for route in ("breakout", "continuation", "pullback")},
                "opposite_qualified_directions_abstain": conflict,
                "live_risk_and_confirmation_gates": "unchanged"}
    if qualified and not conflict and route_snapshot is not None:
        priority = route_snapshot.get("routes") or [
            "breakout", "continuation", "pullback"]
        qualified.sort(key=lambda p: (
            priority.index(p["entry_route"]) if p.get("entry_route") in priority
            else len(priority)))
    return qualified[0] if qualified and not conflict else None


def rsi_rejection_shadow(prices, direction, setup, native_state, reason, stage):
    """Read-only counterfactual: evaluate cost/target after RSI veto, never approve."""
    if (ENTRY_REFINEMENT_MODE != "capture" or native_state is None
            or reason != "5m_rsi_direction_mismatch_or_flat"):
        return None
    try:
        evidence = {
            "policy": "rsi_veto_counterfactual_v1",
            "stage": stage, "direction": direction,
            "strategy": (setup or {}).get("strategy", "breakout"),
            "bar": native_state["minute_bars"][-1]["start"],
            "bar5": native_state["last5_start"],
            "quote": native_state["quote"], "approval": False,
            "live_gate_unchanged": True, "outcome_verified": False,
            "rsi_values": native_state["rsi5"]["rsi"][-2:],
        }
        shadow = calculate_plan(prices, direction, setup=setup,
                                native_state=native_state, record_barrier_audit=False)
        evidence["risk_plan_available"] = shadow is not None
        if shadow is not None:
            evidence["risk_plan"] = {k: shadow[k] for k in
                                     ("price", "stop", "target1", "target2", "rr1", "rr2")}
        LOG.info("RSI_VETO_COUNTERFACTUAL %s", json.dumps(evidence, sort_keys=True))
        return evidence
    except Exception as exc:
        LOG.warning("RSI_VETO_COUNTERFACTUAL_FAILED error=%s live_gate_unchanged=true",
                    type(exc).__name__)
        return None


def assess_candidate(prices, direction, setup, observations=None, diagnostics=None, native_state=None):
    """Apply the SAME price, cost, context and direction gates per strategy."""
    def mark(reason):
        if diagnostics is not None:
            diagnostics["reason"] = reason
    curr = native_state["quote"] if native_state is not None else prices[-1]
    strength = rsi(prices)
    LOG.info("PREWATCH candidate strategy=%s direction=%s price=%.1f rsi1=%.1f",
             (setup or {}).get("strategy", "breakout"),
             "LONG" if direction == 1 else "SHORT", curr, strength)
    if setup is not None and setup.get("strategy") == "trend_retest":
        momentum_ok, momentum_reason, directional5, directional15 = (
            trend_retest_momentum_gate(prices, direction))
        if not momentum_ok and native_state is not None:
            upper=direction_priority(native_state,direction,curr,None,
                                     native_state['minute_bars'][-1]['start']+60)
            ranked = ranked_entry_evidence(native_state,direction,curr)
            if upper.get('dominant_intact') or ranked['may_override_minor_reaction']:
                momentum_ok=True
        if not momentum_ok:
            LOG.info("RETEST MOMENTUM WATCH BLOCKED side=%s reason=%s directed5m=%.3f%% directed15m=%.3f%%",
                     "LONG" if direction == 1 else "SHORT",
                     momentum_reason, directional5, directional15)
            mark("retest_momentum")
            return None
    context = None
    if native_state is not None or observations is not None:
        context_ok, context_reason, context = (
            native_context_gate(native_state, direction, (setup or {}).get("strategy", "breakout"),
                breakout_level=(setup or {}).get("level"),
                allow_sealed_breakout=ENTRY_REFINEMENT_MODE == "capture")
            if native_state is not None else sampled_context_gate(
                observations, direction, (setup or {}).get("strategy", "breakout")))
        if not context_ok:
            if diagnostics is not None:
                diagnostics["context_reason"] = context_reason
            LOG.info("CLOSED-BUCKET watch BLOCKED side=%s reason=%s context=%s",
                     "LONG" if direction == 1 else "SHORT", context_reason, context)
            mark("sampled_context")
            return None
        allowed, reason, sampled_rsi5 = five_minute_rsi_entry_gate(
            observations, direction, setup=setup, native_state=native_state)
        if not allowed:
            LOG.info("5m RSI watch direction BLOCKED side=%s reason=%s rsi=%s",
                     "LONG" if direction == 1 else "SHORT", reason, sampled_rsi5)
            mark("rsi_direction")
            shadow = rsi_rejection_shadow(prices, direction, setup, native_state, reason, "watch")
            if diagnostics is not None and shadow is not None:
                diagnostics["rsi_veto_counterfactual"] = shadow
            return None
    else:
        sampled_rsi5 = None
    plan = calculate_plan(prices, direction, setup=setup, native_state=native_state)
    if plan is None:
        mark("risk_or_target")
        LOG.info("PREWATCH candidate cost/risk/target rejected strategy=%s direction=%s",
                 (setup or {}).get("strategy", "breakout"), direction)
    if plan is not None:
        mark("qualified")
        if native_state is not None:
            plan["data_source"] = native_state["source"]
            plan["native_5m_start"] = native_state["last5_start"]
            plan["native_5m_count"] = len(native_state["five_bars"])
            plan["native_watch_1m_start"] = native_state["minute_bars"][-1]["start"]
            plan["rsi5"] = sampled_rsi5
        plan["sampled_rsi5"] = sampled_rsi5  # Legacy schema alias; see data_source.
        plan["sampled_context"] = context
        plan["rsi_direction_status"] = reason if native_state is not None or observations is not None else None
        plan = annotate_rsi_context(plan, native_state)
    return plan


def review_setup(prices, native_state, diagnostics, crossing=None):
    """Apply the live screen and log the risk checks for earlier setups."""
    plan = classify(prices, native_state=native_state, diagnostics=diagnostics)
    if diagnostics.get("reason") in {"price_deviation", "strategy_conflict",
                                    "insufficient_samples", "native_volatility_unavailable"}:
        if crossing is not None:
            diagnostics["completed_level_crossing"] = dict(crossing, quote=native_state["quote"], approval=False)
        return plan

    early_setups = []
    if crossing is not None:
        early_setups.append(("quote_crossed_completed_level", crossing))
    resumption = diagnostics.get("fast_resumption", {})
    if resumption.get("status") == "early_reclaim":
        early_setups.append(("completed_minute_repeated_level_reclaim", resumption["setup"]))
    for source, setup in early_setups:
        detail = {}
        review = dict(source=source, strategy=setup["strategy"], direction=setup["direction"],
                      level=setup["level"], quote=native_state["quote"], approval=False)
        try:
            scenario = assess_candidate(prices, setup["direction"], setup,
                                        native_state=native_state, diagnostics=detail)
            review["reason"] = detail.get("reason", "unknown")
            if detail.get("rsi_veto_counterfactual") is not None:
                review["rsi_veto_counterfactual"] = detail["rsi_veto_counterfactual"]
            if scenario is not None:
                review["risk_plan"] = {k: scenario[k] for k in (
                    "price", "stop", "target1", "target2", "rr1", "rr2")}
                # The fully risk/context/RSI-qualified quote crossing may
                # open the standard 30-second stage-two WATCH in capture mode.
                # A repeated-level reclaim stays read-only research.
                if (plan is None and source == "quote_crossed_completed_level"
                        and ENTRY_REFINEMENT_MODE == "capture"):
                    scenario["entry_route"] = "quote_crossing"
                    scenario["quote_crossing_level"] = setup["level"]
                    plan = scenario
                    review["approval"] = True  # Watch only; never an order.
                    diagnostics["reason"] = "qualified"
                    diagnostics["quote_crossing_promoted"] = True
        except Exception as exc:
            review.update(reason="early_review_unavailable", error=type(exc).__name__)
        diagnostics.setdefault("early_candidate_reviews", []).append(review)
    return plan


def confirm_watch(prices, watch, age_seconds, observations=None, diagnostics=None, native_state=None):
    """Separate second-stage ENTRY REVIEW with fresh price confirmation.

    Used for user-side manual checking only, not a guaranteed market entry.
    Native mode verifies candle continuity; orderbook depth remains unverified.
    """
    def mark(reason):
        if diagnostics is not None:
            diagnostics["reason"] = reason

    if watch is None or age_seconds < confirmation_age(structure_first_active(), watch) or age_seconds > ENTRY_CONFIRM_MAX_AGE_SECONDS:
        mark("invalid_watch_age")
        return None
    if len(prices) < MIN_SAMPLES:
        mark("insufficient_samples")
        return None
    direction = watch["direction"]
    current = native_state["quote"] if native_state is not None else prices[-1]
    initial = watch["price"]
    relative = direction * (current / initial - 1)
    # Do not chase >0.10% in the favorable direction or accept >0.10% failed breakout.
    if relative < -ENTRY_MAX_CHASE_PCT or relative > ENTRY_MAX_CHASE_PCT:
        mark("price_deviation")
        return None
    entry_quality = None
    ranked_confirmation = None
    if native_state is not None:
        quality_ok, quality_reason, entry_quality = confirmation_quality(native_state, watch)
        if not quality_ok:
            mark(quality_reason)
            return None
        ranked_confirmation = ranked_entry_evidence(native_state,direction,current,watch.get('target1'))
    m5 = (current / prices[-6] - 1) * 100
    m15 = (current / prices[-16] - 1) * 100
    macd_line = [a - b for a, b in zip(ema(prices, 12), ema(prices, 26))]
    macd, sig = macd_line[-1], ema(macd_line, 9)[-1]
    strength = rsi(prices)
    if direction == 1:
        valid = macd > sig and m5 >= .04 and m15 >= .10
    else:
        valid = macd < sig and m5 <= -.04 and m15 <= -.10
    if watch.get("strategy", "breakout") != "breakout":
        valid = (confirm_structure(prices, watch, ema, rsi, current_price=current)
                 if native_state is not None else confirm_structure(prices, watch, ema, rsi))
    elif ENTRY_REFINEMENT_MODE == 'capture' and native_state is not None:
        fresh = breakout_evidence(prices, native_state, ema, adaptive=True)
        valid = valid or fresh['breakout_long' if direction == 1 else 'breakout_short']
    if not valid:
        if entry_quality and (entry_quality['priority'].get('dominant_intact')
                or ranked_confirmation['may_override_minor_reaction']):
            valid = True
    if not valid:
        mark("structure_or_momentum")
        return None
    if watch.get("strategy") == "trend_retest":
        momentum_ok, momentum_reason, directional5, directional15 = (
            trend_retest_momentum_gate(prices, direction))
        if not momentum_ok and entry_quality and (entry_quality['priority'].get('dominant_intact')
                or ranked_confirmation['may_override_minor_reaction']):
            momentum_ok=True
        if not momentum_ok:
            LOG.info("RETEST MOMENTUM CONFIRM BLOCKED side=%s reason=%s directed5m=%.3f%% directed15m=%.3f%%",
                     "LONG" if direction == 1 else "SHORT",
                     momentum_reason, directional5, directional15)
            mark("retest_momentum")
            return None
    context = None
    if native_state is not None or observations is not None:
        context_ok, context_reason, context = (
            native_context_gate(native_state, direction, watch.get("strategy", "breakout"),
                breakout_level=watch.get("level"),
                allow_sealed_breakout=ENTRY_REFINEMENT_MODE == "capture")
            if native_state is not None else sampled_context_gate(
                observations, direction, watch.get("strategy", "breakout")))
        if not context_ok:
            if diagnostics is not None:
                diagnostics["context_reason"] = context_reason
            LOG.info("CLOSED-BUCKET confirm BLOCKED side=%s reason=%s context=%s",
                     "LONG" if direction == 1 else "SHORT", context_reason, context)
            mark("sampled_context")
            return None
        allowed, reason, sampled_rsi5 = five_minute_rsi_entry_gate(
            observations, direction, setup=watch, native_state=native_state)
        if not allowed:
            LOG.info("5m RSI confirm direction BLOCKED side=%s reason=%s rsi=%s",
                     "LONG" if direction == 1 else "SHORT", reason, sampled_rsi5)
            mark("rsi_direction")
            shadow = rsi_rejection_shadow(prices, direction, watch, native_state, reason, "confirm")
            if diagnostics is not None and shadow is not None:
                diagnostics["rsi_veto_counterfactual"] = shadow
            return None
    else:
        sampled_rsi5 = None
    plan = calculate_plan(prices, direction, setup=watch, native_state=native_state)
    if plan is None:
        mark("risk_or_target")
        LOG.info("CONFIRM candidate cost/risk/target rejected strategy=%s direction=%s",
                 watch.get("strategy", "breakout"), direction)
    if plan is not None:
        mark("qualified")
        if native_state is not None:
            plan["data_source"] = native_state["source"]
            plan["native_5m_start"] = native_state["last5_start"]
            plan["native_5m_count"] = len(native_state["five_bars"])
            plan["rsi5"] = sampled_rsi5
            plan["entry_quality"] = entry_quality
            plan['entry_quality']['priority']=direction_priority(
                native_state,direction,current,plan['target1'],
                native_state['minute_bars'][-1]['start']+60)
            plan['entry_quality']['ranked_entry'] = plan['entry_decision_priority']
            # Preserve the frozen sealed-level crossing evidence at stage two.
            # Confirmation still enforces the original data, cost, stop, RSI,
            # <=0.1% quote drift, minimum age and structural level hold.
            if watch.get("entry_route") == "quote_crossing":
                plan["entry_route"] = "quote_crossing"
                plan["quote_crossing_level"] = watch.get("quote_crossing_level")
            if watch.get('strategy','breakout') == 'breakout' and not breakout_confirmation_allowed(
                    plan, breakout_evidence(prices,native_state,ema,
                        adaptive=ENTRY_REFINEMENT_MODE == 'capture')):
                mark(BREAKOUT_CONFIRMATION_REJECT)
                return None
        plan["sampled_rsi5"] = sampled_rsi5  # Legacy schema alias; see data_source.
        plan["sampled_context"] = context
        plan["rsi_direction_status"] = reason if native_state is not None or observations is not None else None
        plan = annotate_rsi_context(plan, native_state)
    return plan


def format_entry_alert(plan, observed_at_utc, reference_number=None):
    """Send only the actionable 9-line, USDT-first, KST observation summary.

    Full market diagnostics and filter decisions remain in Railway logs.
    Manual entries must verify live venue price, contract size and fees.
    """
    return format_compact_entry_alert(
        plan, observed_at_utc, reference_number=reference_number,
        reference_balance=REF_BALANCE, leverage=LEVERAGE,
        max_margin_fraction=MAX_MARGIN_FRACTION,
    )


def verified_reversal_exception(now, side, state, plan=None):
    """Permit early opposite-side review ONLY on a strict closed-bucket reversal.

    The global 45m cooldown, daily cap, two-stage confirmation, no-chase and
    net cost/risk checks are NOT waived. Directional RSI is secondary evidence.
    """
    previous_at = state.get("last_time")
    if previous_at is None or state.get("last_side") == side:
        return False
    elapsed = now - previous_at
    if not (COOLDOWN <= elapsed < REVERSAL_COOLDOWN):
        return False
    if not isinstance(plan, dict):
        return False
    if plan.get("side") != side or plan.get("strategy") not in ("breakout", "trend_retest"):
        return False
    context = plan.get("sampled_context") or {}
    try:
        direction = 1 if side == "롱" else -1
        entry, stop, target = (float(plan[key]) for key in
                               ("price", "stop", "target1"))
        rr, loss = float(plan["rr1"]), float(plan["net_loss"])
        risk_valid = (entry > 0 and stop > 0 and target > 0 and
                      direction * (entry - stop) > 0 and
                      direction * (target - entry) > 0 and
                      0 < loss <= REF_BALANCE * RISK_FRACTION + 1e-7 and
                      rr >= MIN_NET_RR - 1e-7)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return (risk_valid and context.get("reversal_confirmed") is True and
            plan.get("rsi_direction_status") == "5m_rsi_direction_aligned")


def format_reversal_pre_watch(plan, at_kst):
    """Information-only verified reversal watch, never an entry permission."""
    context = plan.get("sampled_context") or {}
    return (
        f"[LBank BTCUSDT | {plan['side']} 전환 사전포착 - 진입 미확정]\n"
        f"한국시간: {at_kst}\n"
        f"현재 참고가격: {plan['price']:,.1f} USDT\n"
        f"완료된 5분 가격표본 2구간 회복: {context.get('reversal_10m_pct', 0):+.2f}%\n"
        f"완료된 최신 5분 구간 움직임: {context.get('reversal_last5_pct', 0):+.2f}%\n"
        "기존 반대 방향 알람의 90분 제한 중 검증된 전환 후보를 포착했습니다.\n"
        "※ 2단계 재확인 전이므로 진입 추천이나 확정 알람이 아닙니다.\n"
        "※ 수수료 포함 위험·손절·목표의 추가 검증 및 거래소 실제 5분봉/호가 확인 필요.\n"
        "※ 거래소 원본 OHLCV/거래량이 아닌 1분 선물 가격표본 기반입니다. 자동주문 없음."
    )


def alert_gate(now, side, state, plan=None):
    day = datetime.fromtimestamp(now, tz=timezone(timedelta(hours=9))).date().isoformat()
    if day != state["day"]:
        state["day"], state["count"] = day, 0
    # Quiet hours apply only to discretionary entry and reversal pre-watch.
    # Sent-signal/actual-position risk and target notices bypass this gate.
    if is_quiet_new_entry_time(now):
        return "sleep_hours"
    if state["count"] >= MAX_DAILY_ALERTS:
        return "daily_cap"
    if state["last_time"] is not None:
        elapsed = now - state["last_time"]
        if elapsed < COOLDOWN and not (ENTRY_REFINEMENT_MODE == "capture"
                and stopped_retry_allowed(now, side, state, plan)):
            return "global_cooldown"
        if side != state["last_side"] and elapsed < REVERSAL_COOLDOWN:
            if not verified_reversal_exception(now, side, state, plan):
                return "reverse_cooldown"
    return "ok"


def record_alert(now, side, state, plan=None):
    if alert_gate(now, side, state, plan=plan) != "ok":
        raise ValueError("alert gate disallowed sending")
    used_retry = (ENTRY_REFINEMENT_MODE == "capture"
                  and stopped_retry_allowed(now, side, state, plan))
    record_retry_state(now, state, plan, used_retry)
    if used_retry:
        LOG.info("STOPPED_SIGNAL_REENTRY_SENT policy=%s direction=%s used=1 max_retries=1",
                 SEALED_BREAKOUT_POLICY, plan["direction"])
    state["last_time"], state["last_side"] = now, side
    state["count"] += 1


def run():
    exchange = ccxt.lbank({"enableRateLimit": True, "timeout": 12000,
                           "options": {"defaultType": "swap"}})
    exchange.load_markets()
    if not exchange.market(SYMBOL).get("swap"):
        raise RuntimeError("Refuse to monitor spot instrument")
    LOG.info("LBank BTCUSDT: TWO-STAGE fee-aware entry-review monitor started. REF_BALANCE=%.4f risk_pct=%.2f leverage=%.0fx max_margin_pct=%.1f; NO orders",
             REF_BALANCE, 100 * RISK_FRACTION, LEVERAGE, MAX_MARGIN_FRACTION * 100)
    LOG.info("ENTRY_NOTIFICATION_SCHEDULE timezone=KST quiet_hours_enabled=%s "
             "entry_hours=%s risk_notifications=always_on",
             quiet_hours_enabled(),
             "quiet=Wed-Sat 23:00-to-next-day-06:00" if quiet_hours_enabled() else "24h")
    # Runs in a daemon so health checks cannot hold up market or stop warnings.
    threading.Thread(target=TELEGRAM_DELIVERY.startup_probe_once,
                     name="lbank-telegram-one-time-diagnostic",
                     daemon=True).start()
    cached_observations, cached_alert_state = load_snapshots(
        SAMPLE_STORE_PATH, SYMBOL, POLL)
    observations = deque(cached_observations, maxlen=360)
    LOG.info("price_sample_cache_restored=%d", len(observations))
    # Only the writer thread owns a writable native DB connection. The entry
    # reader fails closed on missing, stale or discontinuous native history.
    if os.getenv("LBANK_NATIVE_CANDLES_ENABLED", "true").lower() == "true":
        NativeCandleThread().start()
        LOG.info("NATIVE_CANDLES collection enabled; entry_source=native readiness_required=true")
    # ZB runtime supervisor is isolated from the existing risk/entry loop.
    if os.getenv("LBANK_ZB_RUNTIME_ENABLED", "true").lower() == "true":
        try:
            from lbank_zb.runtime import RuntimeThread
            threading.Thread(target=RuntimeThread(sender=TELEGRAM_DELIVERY.send).run,
                             name="lbank-zb-connection-supervisor",daemon=True).start()
        except Exception as exc:
            LOG.error("ZB_RUNTIME_INIT_FAILED exception=%s existing_risk_loop_unchanged=true",type(exc).__name__)
    native_feed = NativeEntryFeed()
    if os.getenv("LBANK_ZB_ENGINE_ENABLED", "false").lower() == "true":
        try:
            from lbank_zb.service import EngineThread
            EngineThread().start()
        except Exception as exc:
            LOG.error("ZB_ENGINE_INIT_FAILED exception=%s existing_risk_loop_unchanged=true", type(exc).__name__)
    market_context = None
    try:
        market_context = MarketContextThread()
        market_context.start()
        LOG.info("MARKET_CONTEXT enabled source=CoinGecko poll_seconds=300 "
                 "btc_d=true usdt_d=true usdt_usd=true supply=true live_gate=false")
    except Exception as exc:
        LOG.warning("MARKET_CONTEXT_INIT_FAILED exception=%s existing_alerts_unchanged=true",type(exc).__name__)
    risk_tracker = SignalRiskTracker(path=os.getenv(
        "LBANK_SIGNAL_FOLLOWUP_STATE_PATH", "/data/lbank_signal_followups.json"))
    rsi_research = ResearchTracker()  # Shadow stats only; not an entry gate
    neutral_exit_study = NeutralExitStudy(path=os.getenv(
        "LBANK_NATIVE_NEUTRAL_EXIT_RESEARCH_STATE_PATH", "/data/lbank_native_neutral_exit_study.json"))
    LOG.info("neutral_exit_shadow_study=enabled; logging hypotheses only, no new Telegram exit alerts")
    position_ledger = PositionState()
    position_bot = TelegramBot(position_ledger)
    performance = None
    divergence_study = None
    technique_study = None
    try:
        technique_study = TechniqueStudy(os.getenv(
            "LBANK_PUBLIC_TECHNIQUE_STUDY_DB", "/data/lbank_public_technique_study.sqlite3"),
            REF_BALANCE, fee=TAKER_FEE, slippage=STOP_SLIPPAGE, funding=FUNDING_BUFFER)
        LOG.info("PUBLIC_TECHNIQUES enabled paper_strategies=4 live_gate=false live_entry_added=false "
                 "original_rsi_window=250 study_only_hourly_history=300")
    except Exception as exc:
        LOG.error("PUBLIC_TECHNIQUES unavailable exception=%s existing_entries_unchanged=true",type(exc).__name__)
    try:
        divergence_study = DivergenceStudy(os.getenv(
            "LBANK_RSI_DIVERGENCE_STUDY_DB", "/data/lbank_rsi_divergence_study.sqlite3"), REF_BALANCE)
        LOG.info("RSI_DIVERGENCE enabled annotation_only=true independent_paper=true live_gate=false "
                 "pivot_right_bars=2 rsi50_required_for_existing=false")
    except Exception as exc:
        LOG.error("RSI_DIVERGENCE study_unavailable exception=%s existing_entries_unchanged=true", type(exc).__name__)
    # Separate reader/sender: existing study rules and safety loop are untouched.
    if os.getenv("LBANK_PAPER_NOTIFICATIONS_ENABLED", "false").lower() == "true":
        try:
            threading.Thread(target=PaperNotificationThread().run,
                             name="lbank-paper-notification-worker",daemon=True).start()
        except Exception as exc:
            LOG.error("PAPER_NOTIFICATION_START_FAILED type=%s", type(exc).__name__)
    pending_journal = []
    performance_path = os.getenv("LBANK_PERFORMANCE_DB", "/data/lbank_performance.sqlite3")
    journal_recovery = JournalRecovery(lambda: PerformanceBook(
        performance_path, REF_BALANCE, goal_pct=DAILY_GOAL_PCT))
    storage_reserve = StorageReserve(os.path.dirname(performance_path))
    operational_notices = OperationalNotices(telegram)
    performance = journal_recovery.get(time.time())
    if performance is not None:
        LOG.info("PERFORMANCE_V3 ready daily_goal_pct=7 report_kst=22:50 "
                 "partial_exit=50pct source=ticker_samples actual_account_pnl=false")
        LOG.info("TREND_RUNNER enabled=%s policy=%s atr=14 trail_atr=2 "
                 "ema=9/21 max_tracking_hours=6 goal_is_exit_cap=false validated_profit=false",
                 RUNNER_ENABLED, POLICY_VERSION)
    LOG.info("position_report_tracking=enabled; recorded_position_present=%s", bool(position_ledger.position))
    # Read-only reconstruction of the latest public signal in a separate thread.
    # No account state, Telegram calls, source DB changes or live strategy gates.
    threading.Thread(target=audit_recent_entry, args=(classify, confirm_watch, dict(
        fee=TAKER_FEE, slippage=STOP_SLIPPAGE, funding_buffer=FUNDING_BUFFER,
        reference_balance=REF_BALANCE, risk_fraction=RISK_FRACTION,
        leverage=LEVERAGE, max_margin_fraction=MAX_MARGIN_FRACTION)),
        name="lbank-entry-replay-audit", daemon=True).start()
    # Official macro feeds are polled in an independent daemon thread.
    # No macro network call can block ticker sampling, stop-risk warning,
    # RSI validation or any other market-monitor action.
    try:
        MacroMonitor(
            sender=telegram,
            state_path=os.getenv("LBANK_MACRO_STATE_PATH", "/data/lbank_macro_state.json"),
        ).start()
        LOG.info("MACRO integration enabled official BLS/Fed news + BLS/BEA schedule; informative only")
    except Exception as exc:
        LOG.error("MACRO integration failed to start exception=%s", type(exc).__name__)
    # Independent read-only LBank futures order-book data collection.
    # Non-fatal in case this public API is inaccessible in this deployment.
    # It NEVER affects the existing entry/safety rules or live Telegram sends.
    if os.getenv("LBANK_ORDERBOOK_SHADOW_ENABLED", "true").lower() == "true":
        try:
            OrderBookShadowThread(
                interval_seconds=int(os.getenv(
                    "LBANK_ORDERBOOK_SHADOW_INTERVAL_SECONDS", "30"))).start()
            LOG.info("ORDERBOOK_SHADOW integration started independent daemon")
        except Exception as exc:
            LOG.error("ORDERBOOK_SHADOW_INIT_FAILED exception=%s details=%s",
                      type(exc).__name__, str(exc)[:150])
    LOG.info("risk_snapshot_poll=%ds setup_review_poll=%ds watch_confirmation_poll=%ds "
             "min_watch_age=30 source=native_candles quote_risk_polling=true",
             RISK_POLL, POLL, RISK_POLL)
    LOG.info("ENTRY_TIMING_POLICY policy=%s setup_on_new_completed_native_bar=true "
             "periodic_setup_fallback_seconds=%d minute_sample_cadence_unchanged=true "
             "minimum_confirmation_seconds=30 existing_risk_gates_unchanged=true", ENTRY_TIMING_POLICY, POLL)
    LOG.info("ENTRY_REASSESSMENT_POLICY mode=%s quote_crossing_rescan=%s fresh_quote_retry=%s "
             "early_candidate_risk_review_only=true", ENTRY_REFINEMENT_MODE,
             ENTRY_REFINEMENT_MODE == "capture", ENTRY_REFINEMENT_MODE == "capture")
    LOG.info("SEALED_BREAKOUT_POLICY policy=%s enabled=%s flat_close_veto_only=true "
             "post_stop_new_breakout_retry_limit=1 daily_cap=%d monetary_risk_unchanged=true",
             SEALED_BREAKOUT_POLICY, ENTRY_REFINEMENT_MODE == "capture", MAX_DAILY_ALERTS)
    LOG.info("STOP_NOISE_POLICY policy=max_2atr1_1atr5_closed_native_v1 enabled=%s "
             "capture_only=true existing_sent_stops_frozen=true risk_budget_unchanged=true "
             "stop_cap_pct=0.60 size_recomputed=true",
             ENTRY_REFINEMENT_MODE == "capture")
    LOG.info("BREAKOUT_CONFIRMATION_POLICY policy=%s original_trigger_or_existing_higher_priority=true "
             "lost_both_cancel_watch=true extra_wait_seconds=0 profitability_validated=false",
             BREAKOUT_CONFIRMATION_POLICY)
    try:
        with open(__file__, "rb") as source:
            monitor_sha = hashlib.sha256(source.read()).hexdigest()
        with open(os.path.join(os.path.dirname(__file__), "lbank_entry_timing.py"), "rb") as source:
            timing_sha = hashlib.sha256(source.read()).hexdigest()
        LOG.info("ENTRY_TIMING_RUNTIME commit=%s monitor_sha256=%s timing_sha256=%s",
                 os.getenv("RAILWAY_GIT_COMMIT_SHA", "unknown"), monitor_sha, timing_sha)
    except OSError as exc:
        LOG.warning("ENTRY_TIMING_RUNTIME source_hash_unavailable exception=%s", type(exc).__name__)
    LOG.info("ENTRY_QUALITY policy=%s universal_minute_wait=false "
             "priority=hard_risk,higher_structure,target_room,minute_reaction "
             "stop_warnings=always_on early_caution=structure_aware", ENTRY_QUALITY_POLICY)
    LOG.info("PROFIT_PROTECTION_POLICY policy=%s pre_tp1=true profitable_reversal=true legacy_policy_unchanged=true",PROFIT_POLICY)
    LOG.info("SIGNAL_THESIS_POLICY policy=%s frozen_followup_policy_unchanged=true missing_evidence_is_reversal=false "
             "review_hours=6 tracking_hours=24 time_alone_is_exit=false", FOLLOWUP_POLICY)
    LOG.info("NATIVE_TARGET_ROOM policy=%s "
             "single_pivot=ranked repeated_barrier=block stages=watch,confirm additional_wait=false "
             "direction=15m_and_5m_ema max_extension_atr=2.5 historical_range_exception_cap_atr=6", ENTRY_PRIORITY_POLICY)
    LOG.info("ENTRY_REFINEMENT_POLICY mode=%s adaptive_capture=%s "
             "continuation_local_stop=%s profitability_validated=false",
             ENTRY_REFINEMENT_MODE, ENTRY_REFINEMENT_MODE == 'capture',
             ENTRY_REFINEMENT_MODE != 'legacy')
    LOG.info("NATIVE_ENTRY_GEOMETRY range_stop_floor=max(0.05pct,1.5ATR5) "
             "continuation_stop_floor=%s "
             "structural_stop_preserved=true range_floor=cost_solved_TP1 "
             "net_rr1=1.5 risk_limit_unchanged=true",
             "max(0.05pct,2ATR1,1ATR5)" if ENTRY_REFINEMENT_MODE == 'capture' else
             "min(legacy,max(0.05pct,1.5ATR1))" if ENTRY_REFINEMENT_MODE != 'legacy'
             else "max(0.05pct,1.5ATR5)")
    watch = None
    alert_state = cached_alert_state
    last_sample = observations[-1][0] if observations else 0
    startup_done = False
    next_startup_test = 0
    counter_template = {"watched": 0, "confirmed": 0, "expired": 0, "blocked": 0,
                        "suppressed": 0, "range_watch": 0, "trend_watch": 0,
                        "breakout_watch": 0, "range_confirmed": 0,
                        "trend_confirmed": 0, "breakout_confirmed": 0,
                        "data_gap": 0, "journal_unavailable": 0,
                        "no_setup": 0, "retest_momentum": 0,
                        "sampled_context": 0, "rsi_direction": 0,
                        "risk_or_target": 0, "other_reject": 0,
                        "confirm_reject": 0, "quality_wait": 0, "quality_reject": 0}
    counters = dict(counter_template)
    diag_counters = dict(counter_template)
    def count_event(label):
        counters[label] += 1
        diag_counters[label] += 1
    next_log_summary = time.time() + 3600
    next_diag_summary = time.time() + 600
    last_5m_audit = None
    last_entry_diagnostics = {}
    last_setup_key = None
    pressure_observer = PressureObserver()
    integrated_shadow = IntegratedShadow()
    rsi_forward = RsiForwardAudit()
    def record_rsi_forward(diagnostic, at):
        try:
            for event in rsi_forward.record(diagnostic, at):
                LOG.info("RSI_VETO_FORWARD_START %s", json.dumps(event, sort_keys=True))
        except Exception as exc:
            LOG.warning("RSI_VETO_FORWARD_RECORD_FAILED exception=%s live_gates_unchanged=true", type(exc).__name__)
    integrated_last_key = None
    observed_ready_key = None
    first_ready_observed_at = None
    capture_entries = ENTRY_REFINEMENT_MODE == "capture"
    LOG.info("STRUCTURE_FIRST_START policy=%s active=%s live_min_rr=1.5 research_min_rr=1.2 min_watch_age=%s auto_orders=false",
             STRUCTURAL_TARGET_POLICY, structure_first_active(), 15 if structure_first_active() else 30)
    previous_entry_quote = None
    quote_deviation = None
    route_key = None
    trend_route_snapshot = None
    crossing_bucket = None
    reviewed_crossings = set()
    last_early_preview_bar = None
    while True:
        try:
            # Inbound updates use the same authorized existing Telegram chat.
            position_bot.poll()
            price, change24 = get_perpetual_snapshot(exchange)
            now = time.time()
            if performance is None:
                performance = journal_recovery.get(now)
            storage_status = storage_reserve.check()
            native_state, native_diag = native_feed.snapshot(now, price)
            native_key = completed_key(native_state)
            # Independent research engine: no new live permissions or sends.
            try:
                for event in rsi_forward.observe(native_state, now):
                    LOG.info("RSI_VETO_FORWARD_OUTCOME %s", json.dumps(event, sort_keys=True))
            except Exception as exc:
                LOG.warning("RSI_VETO_FORWARD_FAILED exception=%s live_gates_unchanged=true", type(exc).__name__)
            if native_key is not None and native_key != integrated_last_key:
                try:
                    integrated, integrated_outcomes = integrated_shadow.step(native_state)
                    LOG.info("INTEGRATED_STRUCTURE_SHADOW %s", json.dumps(integrated, sort_keys=True))
                    for outcome in integrated_outcomes:
                        LOG.info("INTEGRATED_STRUCTURE_OUTCOME %s", json.dumps(outcome, sort_keys=True))
                    integrated_last_key = native_key
                except Exception as exc:
                    LOG.warning("INTEGRATED_STRUCTURE_SHADOW_FAILED exception=%s live_gates_unchanged=true",
                                type(exc).__name__)
            if capture_entries:
                try:
                    for outcome in BARRIER_AUDIT.observe(native_state):
                        LOG.info("TARGET_BARRIER_FORWARD_AUDIT %s",
                                 json.dumps(outcome, sort_keys=True))
                except Exception as exc:
                    LOG.warning("TARGET_BARRIER_FORWARD_SHADOW_FAILED exception=%s "
                                "live_gates_unchanged=true", type(exc).__name__)
            try:
                for pressure in pressure_observer.step(native_state, now):
                    LOG.info("RESISTANCE_PRESSURE_OBSERVATION %s", json.dumps(pressure,sort_keys=True))
            except Exception:
                LOG.exception("RESISTANCE_PRESSURE_OBSERVATION failed; live gates unchanged")
            if native_key is not None and native_key != observed_ready_key:
                observed_ready_key, first_ready_observed_at = native_key, now
            audit_ready = performance is not None
            if performance is not None:
                try:
                    # Retry an acknowledged notification's failed write before
                    # advancing the model or allowing another entry. A process
                    # crash in the delivery/write interval remains unauditable.
                    while pending_journal:
                        method, args, kwargs = pending_journal[0]
                        getattr(performance, method)(*args, **kwargs)
                        pending_journal.pop(0)
                    for outcome in performance.observe(now, price, native_state=native_state):
                        LOG.info("SIGNAL_MODEL_OUTCOME %s", json.dumps(outcome))
                except Exception as exc:
                    audit_ready = False
                    LOG.error("PERFORMANCE_V2 observe_failed exception=%s", type(exc).__name__)
            if STARTUP_TEST_ENABLED and not startup_done and now >= next_startup_test:
                startup_done = telegram("[LBank BTCUSDT] 2단계 감시 재시작. 시험 알림이며 진입 신호 아님.")
                LOG.info("Telegram startup test %s", "SENT" if startup_done else "FAILED")
                next_startup_test = now + STARTUP_RETRY
            # Self-reported *executed* position has priority over hypothetical alerts.
            observed_prices = [v for _, v in observations][-5:] + [price]
            registered_risk = position_ledger.risk(observed_prices)
            if registered_risk is not None:
                reason, observed_price = registered_risk
                p = position_ledger.position
                side = "롱" if p["side"] == "LONG" else "숏"
                kst_at = datetime.fromtimestamp(
                    now, tz=timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M")
                warning = (
                    f"[LBank BTCUSDT | 긴급 위험 경고 - 신고 {side} 포지션]\\n"
                    f"한국시간: {kst_at}\\n"
                    f"위험 사유: {reason}\\n"
                    f"현재 관측가: {observed_price:,.1f} USDT\\n"
                    f"신고 손절가: {float(p['stop']):,.1f} USDT\\n"
                    f"신고 잔여 수량: {p['quantity']} BTC\\n"
                    "실제 보유 중이라면 지금 LBank 손절·포지션 상태 확인 및 "
                    "시장가 청산을 포함한 위험 축소 검토 필요.\\n"
                    "이 메시지는 서버에 신고된 상태 기준이며 실제 주문을 실행하지 않습니다."
                ).replace("\\n", "\n")
                if position_bot.send(warning):
                    position_ledger.acknowledge_risk(reason)
                    LOG.warning("MANUAL POSITION RISK SENT side=%s reason=%s", side, reason)
                else:
                    LOG.error("MANUAL POSITION RISK TELEGRAM FAILURE")
            profit_reason = position_ledger.profit_check(price,now,native_state) if registered_risk is None else None
            if profit_reason:
                kst_at=datetime.fromtimestamp(now,tz=timezone(timedelta(hours=9))).strftime('%Y-%m-%d %H:%M')
                if position_bot.send(format_position_management(position_ledger.position,profit_reason,price,kst_at)):
                    position_ledger.acknowledge_profit(profit_reason)
                    LOG.info('MANUAL_PROFIT_NOTICE_SENT reason=%s',profit_reason)
            # A self-reported position takes priority over hypothetical signals.
            # Goal notifications are separate from the entry cooldown/daily cap.
            # A sampled price crossing is NOT exchange order execution.
            reported_target_price = position_ledger.target_reached([price])
            if reported_target_price is not None:
                kst_at = datetime.fromtimestamp(
                    now, tz=timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M")
                p = position_ledger.position
                target_message = format_position_target_alert(
                    p, reported_target_price, kst_at)
                if position_bot.send(target_message):
                    position_ledger.acknowledge_target()
                    LOG.info("MANUAL POSITION TARGET NOTICE SENT stage=%d side=%s target=%.1f price=%.1f",
                             p.get("target_stage", 1), p["side"],
                             float(p["target"]), reported_target_price)
                else:
                    LOG.error("MANUAL POSITION TARGET NOTICE DELIVERY FAILED stage=%d",
                              p.get("target_stage", 1))
            # Urgent risk messages bypass entry-alert cooldowns and daily quotas.
            # Only already-SENT hypothetical signals are monitored, not real positions.
            for tracked, reason, observed_price in (
                [] if position_ledger.position else risk_tracker.check(
                    observed_prices, now, native_state=native_state)
            ):
                observed_kst = datetime.fromtimestamp(
                    now, tz=timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M")
                notice = (
                    format_profit_notice(tracked.profit_state,reason,observed_price,observed_kst,f"신호 #{tracked.number} 참고가 기준")
                    if reason.startswith("profit_guard_")
                    else format_target_alert(tracked, observed_price, observed_kst)
                    if reason == "target1_reached"
                    else format_target2_alert(tracked, observed_price, observed_kst)
                    if reason == "target2_reached"
                    else format_runner_alert(tracked, reason, observed_price, observed_kst)
                    if reason in ("trail_update", "target_extended", "trend_exit", "neutral_exit", "time_exit")
                    else format_risk_alert(tracked, reason, observed_price, observed_kst)
                )
                if telegram(notice):
                    if ENTRY_REFINEMENT_MODE == "capture" and arm_stopped_retry(
                            alert_state, tracked, reason, now):
                        save_snapshots(SAMPLE_STORE_PATH, SYMBOL, POLL, observations, alert_state)
                        LOG.info("STOPPED_SIGNAL_REENTRY_ARMED reference=%d policy=%s "
                                 "requires_new_post_stop_closed_breakout=true", tracked.number,
                                 SEALED_BREAKOUT_POLICY)
                    if reason == "risk_caution" and performance is not None:
                        try:
                            performance.record_caution(tracked.number,tracked.sent_at,
                                now,observed_price,tracked.priority_evidence)
                        except Exception as exc:
                            audit_ready = False
                            pending_journal.append(("record_caution",
                                (tracked.number,tracked.sent_at,now,observed_price,tracked.priority_evidence),{}))
                            LOG.error("PERFORMANCE caution_write_failed exception=%s",type(exc).__name__)
                        LOG.info("SIGNAL_PRIORITY_CAUTION reference=%d evidence=%s",
                                 tracked.number,json.dumps(tracked.priority_evidence,sort_keys=True))
                    if reason == "early_invalidation" and performance is not None:
                        try:
                            performance.early_warning(tracked.number, tracked.sent_at,
                                                      now, observed_price)
                        except Exception as exc:
                            audit_ready = False
                            pending_journal.append(("early_warning",
                                (tracked.number, tracked.sent_at, now, observed_price), {}))
                            LOG.error("PERFORMANCE_V2 warning_failed exception=%s", type(exc).__name__)
                    if tracked.pending_runner is not None:
                        LOG.info("RUNNER_FOLLOWUP_SENT reference=%d proposal=%s",
                                 tracked.number, json.dumps(tracked.pending_runner, sort_keys=True))
                    LOG.info("SIGNAL_FOLLOWUP_EVIDENCE reference=%d reason=%s evidence=%s",
                             tracked.number,reason,json.dumps(tracked.priority_evidence,sort_keys=True))
                    risk_tracker.acknowledge(tracked, reason=reason, now=now)
                    LOG.info(
                        "SIGNAL FOLLOWUP SENT reference=%d side=%s reason=%s price=%.1f",
                        tracked.number, "LONG" if tracked.direction == 1 else "SHORT",
                        reason, observed_price)
                else:
                    LOG.error("SIGNAL FOLLOWUP SEND FAILED reference=%d reason=%s",
                              tracked.number, reason)
            # Newly completed native bars must not wait for the unrelated price
            # sample timer. Never promote a forming candle or append a quote.
            sample_due = now - last_sample >= POLL
            confirm_due = watch is not None and now - watch["time"] >= confirmation_age(
                structure_first_active(), watch["plan"])
            new_setup_bar = native_key is not None and native_key != last_setup_key
            setup_due = sample_due or (watch is None and new_setup_bar)
            crossing = None
            crossing_key = None
            retry_due = False
            if quote_deviation is not None and now - quote_deviation.observed_at > ENTRY_CONFIRM_MAX_AGE_SECONDS:
                quote_deviation = None
            if capture_entries and native_key is not None:
                if native_key != route_key:
                    route_key = native_key
                    trend_route_snapshot = rank_entry_routes(native_state)
                    # Independently notify on first completed 5m trend onset.
                    # This informational preview NEVER authorizes an entry or
                    # changes any 2-stage, stop, target, risk or daily entry gate.
                    latest_bar = native_state["last5_start"]
                    if latest_bar != last_early_preview_bar:
                        last_early_preview_bar = latest_bar
                        preview = trend_onset_preview(
                            trend_route_snapshot, native_state, now, alert_state)
                        if preview is not None:
                            if telegram(preview["message"]):
                                record_delivered_preview(alert_state, preview)
                                save_snapshots(SAMPLE_STORE_PATH, SYMBOL, POLL,
                                               observations, alert_state)
                                LOG.info("TREND_EARLY_NOTICE_SENT direction=%d "
                                         "bar=%d formal_entry_approved=false",
                                         preview["direction"], preview["bar"])
                            else:
                                LOG.warning("TREND_EARLY_NOTICE_SEND_FAILED "
                                            "formal_entry_approved=false")
                if native_key[1] != crossing_bucket:
                    crossing_bucket = native_key[1]
                    reviewed_crossings.clear()
                if watch is None:
                    crossing = crossed_completed_level(native_state, trend_route_snapshot,
                                                        previous_entry_quote)
                    if crossing is not None:
                        crossing_key = (crossing["direction"], crossing["level"])
                        if crossing_key in reviewed_crossings:
                            crossing = None
                    if quote_deviation is not None:
                        retry_due = quote_deviation.ready(native_state, native_key[0], ENTRY_MAX_CHASE_PCT)
                    setup_due = (setup_due or crossing is not None or retry_due) and (
                        quote_deviation is None or quote_deviation.allows_setup(native_key[0]))
                previous_entry_quote = native_state["quote"]
            else:
                previous_entry_quote = None
            if sample_due:
                last_sample = now
                observations.append((now, price))
                save_snapshots(SAMPLE_STORE_PATH, SYMBOL, POLL,
                               observations, alert_state)
                if native_state is not None:
                    native_diag["entry_geometry"] = native_entry_geometry(native_state)
                LOG.info("NATIVE_ENTRY_STATUS %s", json.dumps(native_diag, sort_keys=True))
                # Research and neutral-position warnings also use native 5m RSI.
                # Shadow audit runs for every newly completed 5-minute candle.
                # Capture both rejected and validated observations for 7-day
                # forward testing; never create an order or extra entry alert.
                bucket = native_state["last5_start"] // 300 if native_state else None
                if bucket is not None and bucket != last_5m_audit:
                    last_5m_audit = bucket
                    audit_state = native_state["rsi5"]
                    if audit_state is not None:
                        LOG.info("RSI5_NATIVE completed_bucket=%d close=%.1f rsi=%.2f source=%s",
                                 bucket, audit_state["closes"][-1], audit_state["rsi"][-1], NATIVE_SOURCE)
                        sampled_closes = audit_state["closes"]
                        sampled_rsis = audit_state["rsi"]
                        hypotheses, outcomes, neutral_outcomes = {}, [], []
                        if storage_status["research_writable"]:
                            try:
                                hypotheses, outcomes = rsi_research.observe(
                                    bucket, sampled_closes[-1], sampled_closes, sampled_rsis)
                                neutral_outcomes = neutral_exit_study.observe(
                                    bucket, sampled_closes, sampled_rsis)
                            except Exception as exc:
                                LOG.warning("RSI_SHADOW_RECORD_FAILED exception=%s entry_review_continues=true",
                                            type(exc).__name__)
                        for outcome in neutral_outcomes:
                            LOG.info("NEUTRAL_EXIT_SHADOW %s",
                                     json.dumps(outcome, sort_keys=True))
                        long_stall = neutral_stall(sampled_closes, sampled_rsis, 1)
                        short_stall = neutral_stall(sampled_closes, sampled_rsis, -1)
                        LOG.info("RSI5_STUDY completed_bucket=%d %s",
                                 bucket, json.dumps({
                                     "zones":hypotheses,
                                     "neutral_stall_long":long_stall,
                                     "neutral_stall_short":short_stall,
                                     "close":sampled_closes[-1],
                                     "rsi":round(sampled_rsis[-1],2),
                                     "source":NATIVE_SOURCE,
                                     "orderbook":"unverified"},sort_keys=True))
                        for result in outcomes:
                            LOG.info("RSI5_FORWARD %s",json.dumps(result,sort_keys=True))
                        # A registered MANUAL position may receive one neutral
                        # warning. No report: no position or automatic exit inferred.
                        reported = position_ledger.position
                        if (reported is not None and
                                reported.get("opened_at") is not None and
                                now - float(reported["opened_at"]) >= 600 and
                                not reported.get("neutral_notice", False) and
                                reported.get("risk_notice") is None):
                            side_num = 1 if reported["side"] == "LONG" else -1
                            if neutral_stall(sampled_closes, sampled_rsis, side_num):
                                side_text = "롱" if side_num == 1 else "숏"
                                warning = (
                                    "[LBank BTCUSDT | RSI 5분봉 중립 정체 주의 - "
                                    "수동 신고 포지션]\\n"
                                    f"신고 방향: {side_text}\\n"
                                    f"5분봉 종가: {sampled_closes[-1]:,.1f} USDT\\n"
                                    f"5분봉 RSI: {sampled_rsis[-1]:.1f}\\n"
                                    "2회 완료된 5분 구간에서 RSI 40~60 정체와 "
                                    "가격 모멘텀 약화를 관찰했습니다.\\n"
                                    "원본 봉 기반이며 실제 호가·포지션·체결은 별도 확인이 필요합니다.\\n"
                                    "목표까지 무조건 기다리지 말고 수수료, 실제 손익과 "
                                    "LBank 포지션 상태를 확인해 조기청산을 검토하세요.\\n"
                                    "주의 알림일 뿐 실제 청산 주문은 실행하지 않습니다."
                                ).replace("\\\\n", "\\n")
                                if position_bot.send(warning):
                                    reported["neutral_notice"] = True
                                    position_ledger.save()
                                    LOG.warning("MANUAL POSITION NEUTRAL STALL REVIEW SENT side=%s",side_text)
                                else:
                                    LOG.error("MANUAL POSITION NEUTRAL STALL REVIEW SEND FAILED")
            if structure_first_active() and native_key is not None and new_setup_bar and watch is not None:
                # Independent read-only screening during the active watch. A
                # prior candidate must not conceal other early opportunities.
                audit_diagnostics = {}
                audit_plan = review_setup(native_state["prices"],native_state,audit_diagnostics)
                record_rsi_forward(audit_diagnostics, now)
                LOG.info("STRUCTURE_FIRST_PARALLEL_WATCH %s",json.dumps(dict(
                    bar=native_key[0],reason=audit_diagnostics.get("reason"),
                    candidates=audit_diagnostics.get("candidates",[]),
                    fast_resumption=audit_diagnostics.get("fast_resumption",{}),
                    plan_price=audit_plan["price"] if audit_plan else None,
                    approval=False),sort_keys=True))
                last_setup_key = native_key
            if sample_due or confirm_due or setup_due:
                # Preserve minute-indexed strategy timing with native 1m closes.
                # The live quote is used separately for entry/confirmation prices.
                prices = native_state["prices"] if native_state else []
                # Persist raw reference quotes even when no strategy proposes a
                # trade. A failed journal pauses entries but never risk notices.
                if performance is not None:
                    try:
                        performance.sample(now, price)
                    except Exception as exc:
                        audit_ready = False
                        LOG.error("PERFORMANCE_V2 sample_failed exception=%s", type(exc).__name__)
                continuous = native_key is not None
                if not audit_ready:
                    watch = None
                    count_event("journal_unavailable")
                    last_entry_diagnostics = blocked_diagnostic(
                        now, audit_ready, continuous, native_diag)
                    LOG.error("ENTRY JOURNAL UNAVAILABLE new_entries_paused=true risk_notices=active")
                elif not continuous:
                    watch = None
                    count_event("data_gap")
                    last_entry_diagnostics = blocked_diagnostic(
                        now, audit_ready, continuous, native_diag)
                    if performance is not None:
                        performance.sample(now, price, decision=last_entry_diagnostics)
                elif watch is not None:
                    age = now - watch["time"]
                    if age > ENTRY_CONFIRM_MAX_AGE_SECONDS:
                        expired_plan = watch["plan"]
                        watch = None
                        count_event("expired")
                        LOG.info("watch expired; no ENTRY REVIEW signal side=%s strategy=%s price=%.1f",
                                 expired_plan.get("side"), expired_plan.get("strategy"),
                                 expired_plan.get("price"))
                    else:
                        confirm_diag = {}
                        plan = confirm_watch(prices, watch["plan"], age,
                                             native_state=native_state,
                                             diagnostics=confirm_diag)
                        record_rsi_forward(confirm_diag, now)
                        if plan is not None and capture_entries:
                            retry = stopped_retry_allowed(now, plan["side"], alert_state, plan)
                            guard_ok, guard_reason, guard_evidence = capture_entry_guard(
                                plan, watch["plan"], native_state, stopped_retry=retry)
                            LOG.info("CAPTURE_ENTRY_RISK_GUARD allowed=%s reason=%s evidence=%s",
                                     guard_ok, guard_reason, json.dumps(guard_evidence, sort_keys=True))
                            if guard_ok and structure_first_active():
                                revision_evidence = dict(
                                    target_room=guard_evidence.get("target_room"),
                                    extension_atr=plan["entry_decision_priority"].get("extension_atr"),
                                    dominant_intact=guard_evidence.get("dominant_intact"),
                                    fresh_completed_minute=guard_evidence.get("fresh_completed_minute"),
                                    strategy=plan["strategy"],rr1=plan["rr1"])
                                guard_ok, guard_reason = incident_guard(revision_evidence)
                                LOG.info("STRUCTURE_FIRST_FINAL_GATE allowed=%s reason=%s evidence=%s",
                                         guard_ok,guard_reason,json.dumps(revision_evidence,sort_keys=True))
                            if not guard_ok:
                                confirm_diag["reason"] = guard_reason
                                plan = None
                            else:
                                plan["entry_quality"]["capture_guard"] = guard_evidence
                                if plan["strategy"] == "breakout":
                                    shadow_ok, shadow_reason, _ = capture_entry_guard(
                                        plan, watch["plan"], native_state, stopped_retry=retry,
                                        breakout_followthrough=True)
                                    LOG.info("CAPTURE_BREAKOUT_FOLLOWTHROUGH_SHADOW allowed=%s reason=%s "
                                             "direction=%d price=%.1f live_gate=false",
                                             shadow_ok, shadow_reason, plan["direction"], plan["price"])
                        if plan is None:
                            count_event("confirm_reject")
                            if confirm_diag.get("reason") == "await_two_post_watch_closed_minutes":
                                count_event("quality_wait")
                            elif confirm_diag.get("reason") in {
                                    "invalid_native_confirmation_evidence", "quote_not_progressing_from_watch",
                                    "quote_lost_closed_minute_reaction", "closed_minute_followthrough_missing",
                                    "breakout_level_unavailable", "breakout_level_not_held",
                                    "watch_structure_stop_crossed"}:
                                count_event("quality_reject")
                            LOG.info("ALERT_CONFIRM_REJECT reason=%s age_seconds=%.1f strategy=%s",
                                     confirm_diag.get("reason", "other"), age,
                                     watch["plan"].get("strategy"))
                            if confirm_diag.get('reason') == BREAKOUT_CONFIRMATION_REJECT:
                                count_event('quality_reject')
                                LOG.info("WATCH_CANCELLED reason=%s no_additional_wait=true", BREAKOUT_CONFIRMATION_REJECT)
                                watch = None
                            elif capture_entries and confirm_diag.get("reason") == "price_deviation":
                                quote_deviation = QuoteDeviation("confirmation", now, native_key[0], price)
                                LOG.info("WATCH_CANCELLED reason=price_deviation fresh_closed_minute_required=true")
                                watch = None
                                setup_due = False
                        if plan is not None:
                            plan["entry_timing"] = confirmation_evidence(
                                watch, plan, native_state, now, time.time())
                            side = plan["side"]
                            gate_reason = alert_gate(now, side, alert_state, plan=plan)
                            if gate_reason == "ok":
                                # The next reference ID is assigned only after
                                # Telegram delivery succeeds. This same ID is
                                # shown on all later signal followups.
                                # Record fresh stage-two *price progress* separately
                                # from 5m/15m momentum. A structural re-test can
                                # confirm while making almost no fresh progress.
                                proposed_at = float(watch["plan"]["price"])
                                stage_move = (
                                    plan["direction"] * (plan["price"] / proposed_at - 1)
                                    * 100 if proposed_at > 0 else 0.0)
                                plan["confirmation_progress_pct"] = stage_move
                                ctx = plan.get("sampled_context") or {}
                                signed_45m = plan["direction"] * ctx.get(
                                    "trend15_pct", 0.0)
                                LOG.warning(
                                    "ENTRY_EVIDENCE_AUDIT strategy=%s side=%s "
                                    "stage2_signed_progress_pct=%.5f "
                                    "native_1m_to_quote_move5_pct=%.4f "
                                    "native_1m_to_quote_move15_pct=%.4f "
                                    "native_15m_45m_signed_pct=%.4f "
                                    "confirmed_reversal=%s "
                                    "read_only_no_quality_gate_change=true",
                                    plan.get("strategy"), side, stage_move,
                                    plan.get("m5"), plan.get("m15"),
                                    signed_45m, ctx.get("reversal_confirmed"))
                                plan = annotate_market_context(plan,market_context,now)
                                plan = annotate_public_techniques(plan,native_state,now,REF_BALANCE)
                                plan = attach_thesis(plan,native_state,now)
                                plan['profit_policy']=new_policy(plan['direction'],plan['price'],plan['stop'],
                                    TAKER_FEE,STOP_SLIPPAGE,FUNDING_BUFFER)
                                if capture_entries:
                                    plan['profit_policy']['capture_guard_policy'] = CAPTURE_GUARD_POLICY
                                message = format_entry_alert(
                                    plan, datetime.fromtimestamp(now, tz=timezone.utc).isoformat(),
                                    reference_number=risk_tracker.next_number)
                                send_started_at = time.time()
                                if telegram(message):
                                    acknowledged_at = time.time()
                                    plan["entry_timing"].update(send_started_at=send_started_at,
                                        telegram_acknowledged_at=acknowledged_at,
                                        quote_age_when_send_started_seconds=send_started_at-now,
                                        telegram_elapsed_seconds=acknowledged_at-send_started_at,
                                        candidate_to_send_seconds=(
                                            send_started_at - plan["entry_timing"][
                                                "first_qualified_candidate_detected_at"])
                                        if plan["entry_timing"].get(
                                            "first_qualified_candidate_detected_at") is not None
                                        else None,
                                        candidate_to_telegram_ack_seconds=(
                                            acknowledged_at - plan["entry_timing"][
                                                "first_qualified_candidate_detected_at"])
                                        if plan["entry_timing"].get(
                                            "first_qualified_candidate_detected_at") is not None
                                        else None,
                                        nominal_close_to_telegram_ack_seconds=(
                                            acknowledged_at - plan["entry_timing"]["nominal_1m_close_at"])
                                        if plan["entry_timing"].get("nominal_1m_close_at") is not None
                                        else None,
                                        recipient_receipt_verified=False)
                                    LOG.info("ENTRY_DELIVERY_LATENCY %s", json.dumps({
                                        "strategy": plan.get("strategy"),
                                        "route": plan.get("entry_route", "legacy"),
                                        "direction": plan.get("direction"),
                                        "watch_to_ack_seconds": acknowledged_at - watch["time"],
                                        "candidate_to_ack_seconds": plan["entry_timing"].get(
                                            "candidate_to_telegram_ack_seconds"),
                                        "nominal_close_to_ack_seconds": plan["entry_timing"].get(
                                            "nominal_close_to_telegram_ack_seconds"),
                                        "telegram_transport_accepted": True,
                                        "recipient_receipt_verified": False}, sort_keys=True))
                                    reverse_exception = verified_reversal_exception(
                                        now, side, alert_state, plan)
                                    record_alert(now, side, alert_state, plan=plan)
                                    save_snapshots(SAMPLE_STORE_PATH, SYMBOL, POLL,
                                                   observations, alert_state)
                                    sent_signal = risk_tracker.add_sent_signal(plan, now)
                                    LOG.info("ENTRY_QUALITY_SENT reference=%d evidence=%s",
                                             sent_signal.number, json.dumps(plan["entry_quality"], sort_keys=True))
                                    LOG.info("ENTRY_PRIORITY_SENT reference=%d evidence=%s",
                                             sent_signal.number,json.dumps(plan.get('entry_decision_priority'),sort_keys=True))
                                    LOG.info("ENTRY_THESIS_SENT reference=%d evidence=%s",
                                             sent_signal.number,json.dumps(plan.get("followup_thesis"),sort_keys=True))
                                    LOG.info("ENTRY_TIMING_SENT reference=%d evidence=%s",
                                             sent_signal.number, json.dumps(plan["entry_timing"], sort_keys=True))
                                    try:
                                        performance.add(sent_signal.number, plan, now,
                                                        fee=TAKER_FEE, slippage=STOP_SLIPPAGE,
                                                        funding=FUNDING_BUFFER)
                                    except Exception as exc:
                                        audit_ready = False
                                        pending_journal.append(("add", (sent_signal.number, dict(plan), now),
                                            {"fee": TAKER_FEE, "slippage": STOP_SLIPPAGE,
                                             "funding": FUNDING_BUFFER}))
                                        LOG.error("PERFORMANCE_V2 delivered_signal_write_failed exception=%s",
                                                  type(exc).__name__)
                                    count_event("confirmed")
                                    source = plan.get("strategy", "breakout")
                                    count_event({"range_rebound": "range_confirmed",
                                                 "trend_retest": "trend_confirmed",
                                                 "breakout": "breakout_confirmed"}[source])
                                    LOG.info("ENTRY REVIEW SENT strategy=%s side=%s entry=%.1f stop=%.1f t1=%.1f t2=%.1f net_rr=%.2f reverse_exception=%s",
                                             source, side, plan["price"], plan["stop"],
                                             plan["target1"], plan["target2"],
                                             plan["rr1"], reverse_exception)
                                else:
                                    LOG.warning("ENTRY REVIEW SEND FAILED strategy=%s side=%s transport_class=%s no_blind_retry=true",
                                                plan.get("strategy"), side, TELEGRAM_DELIVERY.last_class)
                                    LOG.info("ENTRY_DELIVERY_LATENCY %s", json.dumps({
                                        "strategy": plan.get("strategy"),
                                        "route": plan.get("entry_route", "legacy"),
                                        "direction": plan.get("direction"),
                                        "watch_to_send_seconds": send_started_at - watch["time"],
                                        "candidate_to_send_seconds": (
                                            send_started_at - plan["entry_timing"][
                                                "first_qualified_candidate_detected_at"])
                                            if plan["entry_timing"].get(
                                                "first_qualified_candidate_detected_at") is not None
                                            else None,
                                        "telegram_transport_accepted": False,
                                        "recipient_receipt_verified": False}, sort_keys=True))
                            else:
                                count_event("suppressed")
                                LOG.info("ENTRY REVIEW SUPPRESSED side=%s reason=%s strategy=%s price=%.1f",
                                         side, gate_reason, plan.get("strategy", "breakout"),
                                         plan["price"])
                            watch = None
                if setup_due and continuous and audit_ready and watch is None:
                    last_setup_key = native_key
                    rejection = {}
                    if native_state is not None:
                        trend_route_shadow = (trend_route_snapshot if capture_entries
                                              else rank_entry_routes(native_state))
                        LOG.info("TREND_ROUTE_SHADOW %s",
                                 json.dumps(trend_route_shadow, sort_keys=True))
                        rejection["trend_route_observation"] = dict(
                            regime=trend_route_shadow.get("regime"),
                            direction=trend_route_shadow.get("direction"),
                            priority_basis=trend_route_shadow.get("priority_basis"),
                            approval=False,
                            entry_permission="unchanged")
                        breakout_watch = completed_breakout_watch(native_state, trend_route_shadow)
                        if breakout_watch is not None:
                            direction = breakout_watch["direction"]
                            level = breakout_watch["level"]
                            quote = native_state["quote"]
                            rejection["continuation_watch"] = dict(
                                breakout_watch,
                                family="C" if direction == 1 else "B",
                                observed_at=now,
                                quote=quote,
                                quote_beyond_level=direction * (quote - level) > 0,
                                approval=False,
                            )
                    if crossing is not None:
                        reviewed_crossings.add(crossing_key)
                    proposal = review_setup(prices, native_state, rejection, crossing)
                    record_rsi_forward(rejection, now)
                    if capture_entries:
                        if rejection.get("reason") == "price_deviation":
                            if quote_deviation is None:
                                quote_deviation = QuoteDeviation("setup", now, native_key[0], price)
                        elif quote_deviation is not None:
                            rejection["quote_reassessment"] = quote_deviation.evidence(
                                native_state, native_key[0], now, rejection.get("reason"))
                            quote_deviation = None
                    rejection["quote_gap_observation"] = quote_gap_observation(
                        prices, native_state)
                    trigger = ("quote_crossed_completed_level" if crossing is not None
                               else "fresh_quote_retry_after_deviation" if retry_due
                               else "periodic_and_new_bar" if sample_due and new_setup_bar
                               else "periodic" if sample_due else "new_completed_bar")
                    timing = setup_evidence(native_state, now, time.time(),
                                            first_ready_observed_at, trigger)
                    if proposal is not None:
                        proposal["entry_timing"] = dict(
                            timing,
                            first_qualified_candidate_detected_at=timing["candidate_evaluated_at"],
                            selected_route=proposal.get("entry_route", "legacy"),
                            bar_close_to_first_qualification_seconds=timing[
                                "evaluation_after_nominal_close_seconds"])
                    rejection["entry_timing"] = timing
                    rejection["data_source"] = NATIVE_SOURCE
                    last_entry_diagnostics = rejection
                    performance.sample(now, price, decision=rejection)
                    LOG.info("ENTRY_SETUP_EVALUATED %s", json.dumps(rejection, sort_keys=True))
                    if capture_entries:
                        LOG.info("ENTRY_ROUTE_FUNNEL %s", json.dumps({
                            "bar": native_key[0], "at": now,
                            "quote_observed_at": now, "reason": rejection.get("reason"),
                            "routes": (rejection.get("route_funnel") or {}).get("checks"),
                            "fast_resumption": (rejection.get("fast_resumption") or {}).get("status"),
                            "after_nominal_close_seconds": timing.get(
                                "evaluation_after_nominal_close_seconds"),
                            "first_qualified_candidate": proposal is not None,
                            "telegram_sent": False}, sort_keys=True))
                    if proposal is not None:
                        side = proposal["side"]
                        gate_reason = alert_gate(now, side, alert_state, plan=proposal)
                        if gate_reason == "ok":
                            watch = {"plan": proposal, "time": now}
                            count_event("watched")
                            source = proposal.get("strategy", "breakout")
                            count_event({"range_rebound": "range_watch",
                                         "trend_retest": "trend_watch",
                                         "breakout": "breakout_watch"}[source])
                            LOG.info("watch created %s strategy=%s at %.1f context=%s",
                                     side, source, proposal["price"],
                                     proposal.get("sampled_context"))
                            if verified_reversal_exception(now, side, alert_state, proposal):
                                LOG.info("REVERSE COOLDOWN EXCEPTION WATCH side=%s strategy=%s price=%.1f",
                                         side, source, proposal["price"])
                                prior_preview = alert_state.get("last_reversal_preview")
                                if prior_preview is None or now - prior_preview >= REVERSAL_COOLDOWN:
                                    note = format_reversal_pre_watch(
                                        proposal, datetime.fromtimestamp(
                                            now, tz=timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M"))
                                    if telegram(note):
                                        alert_state["last_reversal_preview"] = now
                                        save_snapshots(SAMPLE_STORE_PATH, SYMBOL, POLL,
                                                       observations, alert_state)
                                        LOG.info("VERIFIED REVERSE PREWATCH SENT side=%s price=%.1f",
                                                 side, proposal["price"])
                                    else:
                                        LOG.warning("VERIFIED REVERSE PREWATCH DELIVERY FAILED side=%s", side)
                        else:
                            count_event("suppressed")
                            LOG.info("WATCH SUPPRESSED side=%s reason=%s strategy=%s price=%.1f",
                                     side, gate_reason, proposal.get("strategy", "breakout"),
                                     proposal["price"])
                    else:
                        count_event("blocked")
                        bucket = rejection.get("reason", "other_reject")
                        if bucket == "market_no_setup":
                            bucket = "no_setup"
                        elif bucket == "insufficient_samples":
                            bucket = "data_gap"
                        if bucket not in counter_template:
                            bucket = "other_reject"
                        count_event(bucket)
            operational_notices.observe(now,
                "journal" if not audit_ready else "native" if native_state is None else
                "storage_" + storage_status["status"] if not storage_status["research_writable"] else None)
            if sample_due:
                LOG.info("contract=BTCUSDT price=%.1f count=%d watch=%s confirmed_total=%d tracked_references=%d",
                         price, len(prices), watch["plan"]["side"] if watch else "none",
                         counters["confirmed"], len(risk_tracker.signals))
                if now >= next_log_summary:
                    LOG.info("ALERT FUNNEL last-hour totals: %s", counters)
                    counters = dict(counter_template)
                    next_log_summary = now + 3600
                if now >= next_diag_summary:
                    LOG.info("NATIVE_SETUP_DIAGNOSTICS %s", json.dumps(last_entry_diagnostics, sort_keys=True))
                    LOG.info("ALERT_DIAGNOSTICS_10M no_setup=%d data_gap=%d journal_unavailable=%d "
                             "retest_momentum=%d sampled_context=%d "
                             "rsi_direction=%d risk_or_target=%d "
                             "confirm_reject=%d watched=%d confirmed=%d "
                             "suppressed=%d quality_wait=%d quality_reject=%d "
                             "(no_setup != rejected trade)",
                             diag_counters["no_setup"], diag_counters["data_gap"],
                             diag_counters["journal_unavailable"],
                             diag_counters["retest_momentum"],
                             diag_counters["sampled_context"],
                             diag_counters["rsi_direction"],
                             diag_counters["risk_or_target"],
                             diag_counters["confirm_reject"],
                             diag_counters["watched"], diag_counters["confirmed"],
                             diag_counters["suppressed"], diag_counters["quality_wait"],
                             diag_counters["quality_reject"])
                    diag_counters = dict(counter_template)
                    next_diag_summary = now + 600
                    LOG.info("ENTRY_OPERATIONAL_STATUS %s", json.dumps(dict(
                        at=now, journal_ready=audit_ready, native=native_diag,
                        storage=storage_status, strategy_reason=last_entry_diagnostics.get("reason")), sort_keys=True))
                if divergence_study is not None and storage_status["research_writable"]:
                    try:
                        study = divergence_study.step(now,price,native_state,calculate_plan,native_context_gate,
                                  baseline_reason=last_entry_diagnostics.get("reason","not_reviewed"))
                        LOG.info("RSI_DIVERGENCE_STUDY %s",json.dumps(study,sort_keys=True))
                    except Exception as exc:
                        LOG.error("RSI_DIVERGENCE study_failed exception=%s existing_entries_unchanged=true",type(exc).__name__)
                if technique_study is not None and storage_status["research_writable"]:
                    try:
                        technique_result = technique_study.step(now,price,native_state,calculate_plan,native_context_gate,
                            baseline_reason=last_entry_diagnostics.get("reason","not_reviewed"))
                        LOG.info("PUBLIC_TECHNIQUES_STUDY %s",json.dumps(technique_result,sort_keys=True))
                    except Exception as exc:
                        LOG.error("PUBLIC_TECHNIQUES study_failed exception=%s existing_entries_unchanged=true",type(exc).__name__)
                if performance is not None:
                    try:
                        digest = performance.daily_message(now)
                        if digest is not None:
                            if market_context is not None:
                                try:
                                    digest += market_context.report_line(now)
                                except Exception as exc:
                                    LOG.warning("MARKET_CONTEXT_REPORT_FAILED exception=%s",type(exc).__name__)
                            if divergence_study is not None:
                                try:
                                    digest += divergence_study.report_line()
                                except Exception as exc:
                                    LOG.error("RSI_DIVERGENCE report_failed exception=%s",type(exc).__name__)
                            if technique_study is not None:
                                try:
                                    digest += technique_study.report_line()
                                except Exception as exc:
                                    LOG.error("PUBLIC_TECHNIQUES report_failed exception=%s",type(exc).__name__)
                            delivered = telegram(digest)
                            performance.report_delivery(now, delivered)
                            LOG.info("PERFORMANCE_DAILY_REPORT delivered=%s actual_pnl=false", delivered)
                    except Exception as exc:
                        LOG.error("PERFORMANCE_V2 report_failed exception=%s", type(exc).__name__)
        except Exception as exc:
            LOG.error("LBank market error (%s): %s", type(exc).__name__, str(exc)[:160])
            last_entry_diagnostics = {"reason": "monitor_error", "at": time.time(),
                                      "strategy_evaluated": False, "error": type(exc).__name__}
            operational_notices.observe(time.time(), "monitor_error")
        time.sleep(RISK_POLL)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    from lbank_market_read import start_market_reader
    start_market_reader()
    try:
        from lbank_minute_observer import start_minute_observer
        start_minute_observer()
    except Exception as exc:
        LOG.warning("MINUTE_OBSERVER_START_FAILED type=%s existing_monitor_unchanged=true", type(exc).__name__)
    run()
