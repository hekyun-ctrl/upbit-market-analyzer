"""Separate closed-frame structural thesis from currently usable direction.
No order permission. A quote breach suspends; a sealed minute breach retires.
Thresholds are conservative policy hypotheses, not calibrated probabilities.
"""
def macro_reference(frames, full_ready, full_direction):
    if full_ready:
        return full_direction
    h = frames.get("1h", {})
    q = frames.get("4h", {})
    score = h.get("score")
    if not h.get("ready") or score is None or abs(score) < 3:
        return None
    d = 1 if score > 0 else -1
    if q.get("ready") and (q.get("score") or 0) * d <= -3:
        return None
    return d


def guard_trend(structural, quote=None):
    result = dict(structural)
    frames = structural.get("frames", {})
    scores = {k: (frames.get(k, {}).get("score") or 0)
              for k in ("1m", "3m", "5m", "15m")}
    ref = macro_reference(frames, structural.get("macro_ready"),
                          structural.get("macro_direction"))
    short = next((d for d in (1, -1)
                  if d*scores["1m"] >= 3 and d*scores["3m"] >= 3
                  and d*scores["5m"] >= 0), 0)
    base = {k: v for k, v in structural.items() if k != "frames"}
    d = structural.get("preferred_direction", 0)
    invalid = structural.get("invalidation")
    one = frames.get("1m", {})
    close = one.get("close") if one.get("ready") else None
    reason = None
    if d and invalid is not None and close is not None and d*(close-invalid) <= 0:
        reason = "sealed_minute_structure_breach"
        base.update(direction=0, forming_direction=0, preferred_direction=0,
                    phase="invalidated", invalidation=None, episode=None,
                    opposite_evidence=0)
    elif d and invalid is not None and quote is not None and d*(quote-invalid) <= 0:
        reason = "quote_structure_breach"
    elif d and ((d*scores["1m"] <= -3 and d*scores["3m"] <= -3
                 and d*scores["5m"] <= 0)
                or (d*scores["5m"] <= -2 and d*scores["15m"] <= -1)):
        reason = "opposing_closed_frames"
    elif d and ref == -d and (d*scores["5m"] < 3 or d*scores["15m"] < 1):
        reason = "countertrend_not_confirmed"
    if reason:
        result.update(direction=0, forming_direction=0, preferred_direction=0,
                      phase="invalidated" if reason == "sealed_minute_structure_breach"
                      else "suspended_conflict")
    result.update(state_version=2, structural_state=base,
                  structural_direction=base.get("preferred_direction", 0),
                  short_term_direction=short, macro_reference_direction=ref,
                  guard_reason=reason, guarded_direction=d if reason else 0,
                  guard_level=invalid if reason else None)
    return result


def center_trend(frames, previous=None):
    """Independent hourly structural anchor. No one-minute or quote flips.

    Count distinct, consecutive sealed hourly candles only. Weak or opposing
    hourly evidence suspends the actionable centre before any opposite thesis
    is confirmed. Two hourly observations and aligned 15m evidence are a
    conservative policy hypothesis, not a calibrated trading result.
    """
    previous = previous or {}
    old = previous.get("center_state") or {}
    h, b, q = (frames.get(k, {}) for k in ("1h", "15m", "4h"))
    stamp = h.get("last_start")
    score = h.get("score")
    if not h.get("ready") or not isinstance(stamp, int) or score is None:
        return {"anchor": old.get("anchor", 0), "stamp": old.get("stamp"),
                "pending": 0, "count": 0, "evidence": 0,
                "direction": 0, "phase": "unavailable"}
    if not old:
        # Migrate the previously persisted V6 hourly evidence, not its 5m
        # preferred direction. Never count that same hourly candle twice.
        prior = previous.get("frames", {}).get("1h", {})
        t = prior.get("last_start")
        s = prior.get("score")
        if prior.get("ready") and isinstance(t, int) and t <= stamp and s is not None and abs(s) >= 3:
            a = 1 if s > 0 else -1
            old = {"anchor": a, "stamp": t, "pending": 0, "count": 0, "evidence": a}
    last = old.get("stamp")
    anchor = old.get("anchor", 0)
    pending, count = old.get("pending", 0), old.get("count", 0)
    def conflict(d):
        return bool(d and q.get("ready") and d*(q.get("score") or 0) <= -3)
    if last is not None and stamp < last:
        return {"anchor": anchor, "stamp": last, "pending": 0, "count": 0,
                "evidence": 0, "direction": 0, "phase": "unavailable"}
    if stamp == last:
        evidence = old.get("evidence", 0)
    else:
        d = 1 if score >= 2 else -1 if score <= -2 else 0
        close, ema, slope = h.get("close"), h.get("ema21"), h.get("ema9_slope")
        evidence = d if (d and close is not None and ema is not None and slope is not None
                         and d*(close-ema)>0 and d*slope>0) else 0
        if last is None or stamp-last != 3600:
            pending, count = 0, 0
        if not evidence or evidence == anchor:
            pending, count = 0, 0
        else:
            count = count+1 if pending == evidence else 1
            pending = evidence
            aligned = b.get("ready") and evidence*(b.get("score") or 0) >= 2
            # Initial strong hourly structure can be labelled without a
            # previous anchor; an actual reversal always needs two closes.
            seed = not anchor and not old and abs(score) >= 3
            if not conflict(evidence) and (seed or (count >= 2 and aligned)):
                anchor, pending, count = evidence, 0, 0
    if anchor and evidence == anchor and not conflict(anchor):
        direction, phase = anchor, "confirmed"
    elif conflict(anchor) or conflict(evidence):
        direction, phase = 0, "higher_frame_conflict"
    elif evidence and evidence != anchor:
        direction, phase = 0, "reversal_pending" if anchor else "awaiting_confirmation"
    else:
        direction, phase = 0, "weakening" if anchor else "undetermined"
    return {"anchor": anchor, "stamp": stamp, "pending": pending, "count": count,
            "evidence": evidence, "direction": direction, "phase": phase}


def apply_center_guard(result, previous=None):
    """Keep timing observations and central swing eligibility distinct."""
    center = center_trend(result.get("frames", {}), previous)
    timing = result.get("preferred_direction", 0)
    timing_phase = result.get("phase")
    reason = None
    if timing and timing != center["direction"]:
        reason = "center_countertrend" if center["direction"] else "center_unconfirmed"
        result.update(direction=0, forming_direction=0, preferred_direction=0,
                      phase="suspended_conflict", guard_reason=reason,
                      guarded_direction=timing, guard_level=result.get("invalidation"))
    result.update(state_version=3, center_state=center,
                  center_direction=center["direction"],
                  center_reference_direction=center["anchor"],
                  center_phase=center["phase"], timing_direction=timing,
                  timing_phase=timing_phase, center_guard_reason=reason)
    return result
