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
