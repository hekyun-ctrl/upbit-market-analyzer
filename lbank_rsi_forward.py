"""Bounded prospective observation of RSI-vetoed hypothetical plans.
No orders, alerts, gate changes, disk writes or claim of actual fills.
The unobserved part of the decision minute is explicitly excluded.
"""
import math
from lbank_integrated_shadow import net, valid
from lbank_native_entry import SOURCE

POLICY = "rsi_veto_forward_v1"
HORIZON = 1800

class RsiForwardAudit:
    def __init__(self):
        self.pending = {}
        self.seen = {}

    def record(self, diagnostic, at):
        """Only caller's live diagnostics; historical replay does not call this."""
        nodes = [diagnostic]
        nodes.extend(diagnostic.get("candidates", []))
        nodes.extend(diagnostic.get("early_candidate_reviews", []))
        new = []
        for node in nodes:
            e = node.get("rsi_veto_counterfactual")
            if not e or e.get("approval") is not False or not e.get("risk_plan_available"):
                continue
            try:
                d = e["direction"]
                p = e["risk_plan"]
                entry, stop, target = (float(p[k]) for k in ("price", "stop", "target1"))
                bar = int(e["bar"])
                if (d not in (-1, 1) or bar + 60 != int(at // 60) * 60
                        or not all(math.isfinite(v) and v > 0 for v in (entry, stop, target))
                        or d * (entry-stop) <= 0 or d * (target-entry) <= 0):
                    continue
                loss = -net(d, entry, stop, True)
                if loss <= 0:
                    continue
                key = (bar, d, e["strategy"], e["stage"])
                if key in self.seen or len(self.pending) >= 128:
                    continue
                first = (int(at // 60) + 1) * 60
                event = dict(policy=POLICY, direction=d, strategy=e["strategy"],
                    stage=e["stage"], bar=bar, decision_at=at, entry=entry,
                    stop=stop, target=target, initial_risk=loss, next=first,
                    first=first, end=first+HORIZON, approval=False,
                    execution_verified=False, funding_verified=False,
                    fee_model="taker_0.06pct_each_side_plus_0.02pct_stop_or_timeout_slippage_and_0.01pct_reserve",
                    partial_entry_minute_excluded=True, performance_claim=False)
                self.seen[key] = at
                self.pending[key] = event
                new.append(dict(event))
            except (KeyError, ValueError, TypeError, OverflowError):
                continue
        self.seen = {k:v for k,v in self.seen.items() if at-v < 7200}
        return new

    def observe(self, state, at):
        if not self.pending:
            return []
        rows = state.get("minute_bars", []) if isinstance(state, dict) else []
        usable = (isinstance(state, dict) and state.get("source") == SOURCE
                  and valid(rows, 60, at, 1))
        by_start = {b["start"]:b for b in rows} if usable else {}
        outcomes = []
        for key, e in list(self.pending.items()):
            def finish(kind, price=None, slippage=False):
                value = None if price is None else net(e["direction"], e["entry"], price, slippage)
                outcomes.append(dict(e, outcome=kind, exit=price,
                    net_per_btc=value, net_r=None if value is None else value/e["initial_risk"]))
                del self.pending[key]
            while e["next"] < e["end"]:
                b = by_start.get(e["next"])
                if b is None:
                    break
                d = e["direction"]
                s, t = e["stop"], e["target"]
                hit_s = b["low"] <= s if d == 1 else b["high"] >= s
                hit_t = b["high"] >= t if d == 1 else b["low"] <= t
                e["next"] += 60
                if hit_s and hit_t:
                    finish("ambiguous_both")
                    break
                if hit_s:
                    finish("stop", min(s,b["open"]) if d == 1 else max(s,b["open"]), True)
                    break
                if hit_t:
                    finish("target", t)
                    break
                if e["next"] >= e["end"]:
                    finish("timeout", b["close"], True)
                    break
            if key in self.pending and at >= e["end"] + 120:
                finish("incomplete")
        return outcomes
