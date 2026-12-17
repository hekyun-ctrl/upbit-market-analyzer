"""Paper only. Observe executable quote snapshots, never assume intraminute fills."""
import logging
from math import isfinite
LOG=logging.getLogger("btc_retest")
KEY="btc_retest_study_v1"

def net(d,entry,exit):
    return d*(exit-entry)-.0007*entry-.0008*exit

def candidate(r,floor=1.5):
    tr=r["trend"]
    if not r.get("history") or not tr:return
    d=tr.get("structural_direction")
    if (not r.get("ready") or not tr.get("ready") or r.get("signal_conflict")
        or d not in (-1,1) or tr.get("timing_direction")!=d or tr.get("macro_direction")==-d
        or tr.get("center_direction")==-d or tr.get("guard_reason") not in (None,"center_unconfirmed")
        or tr.get("center_guard_reason") not in (None,"center_unconfirmed")):return
    for k,n in zip(("1m","3m","5m","15m","1h"),(2,3,3,3,0)):
        t=tr["frames"][k]
        if not t["ready"] or r["frames"][k]["status"]!="fresh" or d*t["score"]<n:return
    one=r["frames"]["1m"]
    if not 0<=r["at"]-one["last_close_epoch"]<35:return
    q=r["quote"]
    e=round(one["vwap20"],1)
    a=one["atr14"]
    if not all(isfinite(v) and v>0 for v in (q,e,a)):return
    if not 0<d*(q-e)<=a or d*(one["ema"]["9"]-one["ema"]["21"])<=0:return
    h=r["history"]
    # Study whether light profile levels can be crossed. Retain dense zones.
    barriers=[z[0 if d==1 else 1] for z in h["resistance" if d==1 else "support"] if z[3]!="thin"]
    barriers+=h["pivots"]["above" if d==1 else "below"]
    room=min([500,5*a]+[d*(b-e)-.00015*e for b in barriers if d*(b-e)>0])
    stop=round(e-d*1.25*a,1)
    target=round(e+d*room,1)
    if room<200 or d*(target-q)<=0 or abs(e-stop)>e*.006:return
    if net(d,e,target)<floor*(-net(d,e,stop)):return
    return dict(d=d,e=e,stop=stop,target=target,at=r["at"],last=r["at"])

def step(state,r,floor=1.5,bars=()):
    now=r["at"]
    s=state.get(KEY)
    if not s:
        plan=candidate(r,floor)
        if plan:
            state[KEY]=plan
            return "candidate",plan,None
        return
    if now<=s["last"]:return
    d=s["d"]
    book=r.get("depth") or {}
    bid,ask=book.get("bid"),book.get("ask")
    if (now-s["last"]>90 or not bid or not ask or not 0<ask-bid<=r["quote"]*.0005
            or max(abs(v-r["quote"]) for v in (ask,bid))>r["quote"]*.0005):
        return "gap",state.pop(KEY),None
    s["last"]=now
    if "opened" not in s:
        tr=r["trend"]
        if (now-s["at"]>300 or r.get("signal_conflict") or not r.get("ready")
            or tr.get("structural_direction")!=d or tr.get("timing_direction")!=d
            or d*(r["quote"]-s["target"])>=0):
            return "expired",state.pop(KEY),None
        price=ask if d==1 else bid
        if not 0<=d*(price-s["e"])<=10:return ("miss",state.pop(KEY),None) if d*(price-s["e"])<0 else None
        if net(d,price,s["target"])<floor*(-net(d,price,s["stop"])) or d*(s["target"]-price)<200:
            return "cost",state.pop(KEY),None
        s.update(opened=now,price=price)
        return "sample",s,None
    p=bid if d==1 else ask
    # Only complete candles entirely after the sampled entry.
    for row in bars[-3:]:
        if not s["opened"]<=row[0]<now-59:continue
        high,low=row[2:4]
        if (low<=s["stop"] if d==1 else high>=s["stop"]):
            adverse=min(p,s["stop"]) if d==1 else max(p,s["stop"])
            return "bar_stop",state.pop(KEY),net(d,s["price"],adverse)
        if (high>=s["target"] if d==1 else low<=s["target"]):
            return "bar_target",state.pop(KEY),net(d,s["price"],s["target"])
    if d*(p-s["stop"])<=0:reason="stop"
    elif d*(p-s["target"])>=0:reason,p="target",s["target"]
    elif now-s["opened"]>=1800:reason="timeout"
    else:return
    return reason,state.pop(KEY),net(d,s["price"],p)

def observe(o,r,bars=()):
    # Independent study state. Never write to trading or notification keys.
    for floor in (1.5,0.9):
        key="paper_vwap_"+str(floor)
        state=o.last_move.setdefault(key,{})
        result=step(state,r,floor,bars)
        if result:
            LOG.info("BTC_RETEST_PAPER floor=%s event=%s plan=%s net_per_btc=%s",floor,*result)
