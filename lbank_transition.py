"""Closed-candle transition evidence for a conditional trigger only."""
from math import isfinite
import lbank_priority
import lbank_alert_audit as audit
import lbank_quiet


def prepare(r, direction):
    tr=r.get("trend") or {}
    d=tr.get("structural_direction")
    center=tr.get("center_direction")
    # Direction has not yet been seeded after a reset. Only consider a
    # future breakout, never alter the trend state or bypass invalidation.
    unseeded=(d==0 and center==0 and tr.get("timing_direction")==0
              and tr.get("preferred_direction")==0 and not tr.get("guard_reason")
              and not tr.get("center_guard_reason") and tr.get("phase")=="undetermined")
    if unseeded:d=(r.get("history") or {}).get("direction")
    if (d not in (-1,1) or direction not in (None,d) or center not in (-1,0,1)
            or (not unseeded and tr.get("timing_direction")!=d) or tr.get("macro_direction")==-d
            or tr.get("preferred_direction")==-d or tr.get("opposite_evidence",0)
            or not tr.get("ready") or not r.get("ready") or r.get("signal_conflict")):
        return None,"structure"
    allowed=(None,"center_unconfirmed","center_countertrend","countertrend_not_confirmed")
    if any(tr.get(k) not in allowed for k in ("guard_reason","center_guard_reason")):
        return None,"hard_guard"
    if audit.opposing(r,d)[0]:
        return None,"opposite"
    frames=r["frames"]
    scores={}
    for k in ("1m","3m","5m","15m","1h"):
        tf=tr.get("frames",{}).get(k,{})
        s=tf.get("score")
        if not tf.get("ready") or frames.get(k,{}).get("status")!="fresh" or not isinstance(s,(float,int)) or not isfinite(s):
            return None,"history"
        scores[k]=d*s
    if (min(scores["5m"],scores["15m"])<2 or scores["1h"]< -1 or
            min(scores["1m"],scores["3m"])<0 or max(scores["1m"],scores["3m"])<3):
        return None,"alignment"
    one=frames["1m"]
    h=r.get("history") or {}
    if not all(k in h for k in ("support","resistance","pivots")):return None,"levels"
    if h.get("direction")!=d or (h.get("pressure_of_7") or 0)<5:return None,"pressure"
    if not all(isinstance(v,(int,float)) and isfinite(v) and v>0 for v in
               (one.get("atr14"),one.get("close"),one.get("vwap20"),r.get("quote"),one.get("volume_multiple"))):
        return None,"data"
    if min(d*(p-one["vwap20"]) for p in (one["close"],r["quote"]))<=0:return None,"vwap"
    quiet=None
    if one["volume_multiple"]<1.25:
        quiet=lbank_quiet.qualify(r,d,scores)
        if not quiet:return None,"volume"
    wt=one.get("wt") or {}
    if wt.get("cross")==-d and wt.get("extreme"):return None,"opposite_extreme"
    if any((frames[k].get("macd") or {}).get("div")==-d for k in ("3m","5m")):
        return None,"divergence"
    ranked,detail=lbank_priority.rank(r,d)
    def agrees(k):
        v=(frames[k].get("macd") or {}).get("hist")
        return isinstance(v,(int,float)) and isfinite(v) and d*v>0
    burst=(one["volume_multiple"]>=1.5 and agrees("1m") and agrees("3m")
           and min(scores["1m"],scores["3m"])>=2)
    if unseeded and not (burst and h["pressure_of_7"]>=6 and
                         min(scores["5m"],scores["15m"])>=3 and
                         tr.get("macro_reference_direction")!=-d):
        return None,"unseeded_weak"
    if not ranked and not burst and not quiet:return None,"momentum"
    if center==-d or scores["1h"]<0:
        if not (burst and h["pressure_of_7"]>=6 and min(scores["5m"],scores["15m"])>=3):
            return None,"countertrend"
    if not ranked:
        ranked=r
        detail=dict(thin=[])
    return (ranked,d,dict(detail,unseeded=unseeded,burst=burst,transition=True,quiet=quiet)),None


def boundary(r,d,level):
    """Require clearance of a nearby zone, never project entry inside it."""
    q=r["quote"]
    one=r["frames"]["1m"]
    atr=one["atr14"]
    if not isinstance(level,(int,float)) or not isfinite(level):return None
    zones=r["history"]["resistance" if d==1 else "support"]
    for z in sorted(zones,key=lambda z:d*z[0]):
        near,far=(z[0],z[1]) if d==1 else (z[1],z[0])
        if d*(far-q)>0 and d*(near-level)<=max(5,.15*atr):
            level=max(level,far,key=lambda x:d*x)
    if d*(level-q)>atr:return None
    return level


def after_trigger(r,d,trigger,why):
    """Treat an already cleared zone separately from the next target obstacle."""
    h=r["history"]
    if why.get("thin") or not why.get("burst") or h["pressure_of_7"]<6:return r
    side="resistance" if d==1 else "support"
    zones=h[side]
    near=0 if d==1 else 1
    z=min((v for v in zones if d*(v[near]-trigger)>0),key=lambda v:d*v[near],default=None)
    if not z or len(z)<4 or z[3]!="thin" or z[2]>=2:return r
    k="swing_high" if d==1 else "swing_low"
    protected=[r["frames"].get(t,{}).get(k) for t in ("5m","15m","1h","4h")]
    protected+=h["pivots"].get("above" if d==1 else "below",[])
    if any(v is not None and z[0]<=v<=z[1] for v in protected):return r
    why["thin"]=[z[:2]]
    return dict(r,history={**h,side:[v for v in zones if v!=z]})
