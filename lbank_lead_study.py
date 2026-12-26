"""Offline candidate comparison. No sender or account access."""
from math import ceil,isfinite
import lbank_follow as engine


def lead(r):
    f=r["frames"]
    one=f["1m"]
    rows=one["volume_window"]
    atr=one["atr14"]
    if (len(rows)!=6 or not engine.valid(atr) or not r["ready"]
        or any(f[k]["status"]!="fresh" for k in ("1m","3m","5m","15m","1h"))
        or not 0<=r["at"]-one["last_close_epoch"]<35):
        return 0
    c,v,w=zip(*rows)
    if (c[-1]!=one["close"] or any(not isfinite(x) for x in c+v+w)
        or max(c)-min(c)>1.5*atr or abs(r["quote"]-c[-1])>.5*atr):
        return 0
    # Choose the direction before looking at event labels.
    d=1 if one["ppo"]["delta"]>0 else -1
    if (d*one["ppo"]["delta"]<=0 or d*one["wt"]["delta"]<=0
        or d*(c[-1]-one["vwap20"])<=0 or d*(c[-1]-c[-4])<=0
        or sum(d*f[k]["macd"]["delta"]>0 for k in ("1m","3m","5m"))<2):
        return 0
    return d


def proposal(r,d):
    """Test the outside of an adjacent band, with a future trigger only."""
    if not d:return "none",None
    f=r["frames"]; one=f["1m"]; q=r["quote"]; atr=one["atr14"]
    h=r["history"]; b=r["depth"]
    if (not engine.edge(r,d) or not 0<b["ask"]-b["bid"]<=q*.0005 or
        r.get("signal_conflict") or engine.alerts.opposing(r,d)[0]):return "conflict",None
    key="swing_high" if d==1 else "swing_low"
    zones=h["resistance" if d==1 else "support"]
    near,far=(0,1) if d==1 else (1,0)
    level=one[key]
    anchor=level
    if not engine.valid(level) or d*(level-q)<0:return "crossed",None
    pad=max(5,.15*atr,b["ask"]-b["bid"])
    # Strong or repeated barriers cannot be ignored or used as a distant trigger.
    for z in sorted(zones,key=lambda z:d*z[near]):
        if d*(z[far]-level)<=0:continue
        if d*(z[near]-level)>atr:break
        if z[2]>1 or z[3]=="contested":return "protected",None
        anchor=z[near]
        level=z[far]
    if d*(level-q)>2.5*atr:return "distance",None
    trigger=d*ceil((d*level+pad)*10)/10
    if d*(trigger-engine.edge(r,d))<=0 or any(z[0]<=trigger<=z[1] for z in zones):return "crossed",None
    worst=d*ceil((d*trigger+min(10,.15*atr))*10)/10
    stop=round(min(level-d*.75*atr,anchor-d*pad,key=lambda x:d*x),1)
    view,_=engine.structural_view(r,d,trigger,participation=False)
    plan=engine.start(dict(view,quote=trigger),d,log_cap=False)
    if not plan:return "target",None
    target=plan["t1"]
    risk=d*(worst-stop)
    if not 0<risk<=worst*.006 or d*(target-worst)<engine.MIN_TARGET_DISTANCE:return "room",None
    loss=risk+.0007*worst+.0008*stop
    rr=(d*(target-worst)-.0007*worst-.0008*target)/loss
    if rr<engine.RR_FLOOR:return "rr",None
    return "candidate",dict(side=d,checks={"trigger":trigger},stop=stop,target=target,evaluated_at=r["at"])


def evaluate(r):
    try:
        d=lead(r)
        why,plan=proposal(r,d)
        return d,why,plan
    except (TypeError,KeyError,IndexError,ValueError,ArithmeticError):
        return 0,"data",None


def replay(rows):
    """Single stream in chronological order, same 15-minute suppression either side."""
    last=None
    for r in rows:
        t=r["frames"]["1m"]["last_close_epoch"]
        if last is not None and t-last<900:continue
        d,why,plan=evaluate(r)
        if plan:
            last=t
            yield t,plan


def compare(bars,t,plan,minutes=1):
    """Minute envelope, no assumed fills. Same-bar order and time edges uncertain."""
    d=plan["side"]
    trigger=plan["checks"]["trigger"]
    at=plan["evaluated_at"]
    if not t<=at<t+60 or not 1<=minutes<=10:raise ValueError("invalid window")
    if minutes==1:
        # Reuse production's conservative two-bar ambiguity convention.
        rows={u:(u,None,float(v["high"]),float(v["low"])) for u,v in bars.items()}
        state,outcome=engine.alerts.conditional_outcome(rows,plan,t+1800)
        if state!="possible":return state,None
        hit=next(j for j in range(2) if d*(rows[t+60*j][2 if d==1 else 3]-trigger)>=0)
        return outcome,hit
    hit=None
    for j in range(30):
        if hit is None and t+60*j>=at+minutes*60:return "untouched",None
        b=bars.get(t+60*j)
        if b is None:return "gap",hit
        lo,hi=float(b["low"]),float(b["high"])
        if not 0<lo<=hi or not isfinite(hi):return "gap",hit
        forward,back=(hi,lo) if d==1 else (lo,hi)
        if hit is None:
            if d*(forward-trigger)<0:continue
            hit=j
        stop=d*(back-plan["stop"])<=0
        target=d*(forward-plan["target"])>=0
        if stop or target:
            if j==hit or (stop and target):return "unknown_order",hit
            return ("stop_first" if stop else "target_first"),hit
    return "open",hit
