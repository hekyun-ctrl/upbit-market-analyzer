"""Causal entry-quality revision for incident 99; no orders or fitted win rates.

Known price obstacles determine targets, not the desired RR. Lower-RR
candidates remain research until cost-adjusted out-of-sample evidence exists.
"""
import math

POLICY = "structure_first_entry_v2"
LIVE_RR = 1.5
RESEARCH_RR = 1.2

def structural_targets(direction, entry, barriers, atr, observed_range):
    """Use known completed-bar obstacles; never manufacture a target from RR."""
    if direction not in (-1, 1) or not all(math.isfinite(v) and v > 0 for v in (entry, atr, observed_range)):
        return None
    d = direction
    levels = sorted({float(p) for p in barriers if math.isfinite(float(p)) and d*(float(p)-entry)>0},
                    key=lambda p: d*p)
    if not levels:
        return None
    # Keep both exits within the observed first obstacle. Target2 is the
    # obstacle itself, not an extrapolation beyond it.
    barrier = levels[0]
    buffer = max(entry*.00015, atr*.08)
    t1 = barrier-d*buffer
    t2 = barrier
    if d*(t1-entry)<=0 or abs(t2-entry)>1.5*observed_range:
        return None
    return t1,t2

def rr_tier(rr):
    """Research bands are not estimates of win probability."""
    if not math.isfinite(rr) or rr < RESEARCH_RR-1e-7:
        return "insufficient"
    if rr < LIVE_RR-1e-7:
        return "research_only"
    return "standard" if rr >= 2-1e-7 else "flexible"

def confirmation_age(enabled, plan):
    # The original independent confirmation checks still apply.
    return 15 if enabled and plan and plan.get("structural_target_policy")==POLICY else 30

def incident_guard(evidence):
    """Independent final safety check, applied again to the fresh quote."""
    try:
        if evidence.get("target_room")!="clear":
            return False,"unverified_target_room"
        extension=float(evidence["extension_atr"])
        if not math.isfinite(extension) or extension>1.5:
            return False,"late_extension"
        if not evidence.get("dominant_intact") and not evidence.get("fresh_completed_minute"):
            if evidence.get("strategy")=="breakout":
                return False,"breakout_fresh_evidence_missing"
        if rr_tier(float(evidence["rr1"])) not in ("flexible","standard"):
            return False,"rr_not_live_qualified"
        return True,"pass"
    except (KeyError,TypeError,ValueError,OverflowError):
        return False,"missing_evidence"
