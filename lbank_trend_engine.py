"""Closed-candle multi-horizon trend assessment, independent of execution.
All thresholds are hypotheses, not calibrated probabilities. Missing history
remains unknown. No private API, orders, leverage changes or formal signals.
"""
import math
import statistics
from lbank_hist_flow import zone as macd_zone
from lbank_trend_guard import guard_trend, macro_reference, apply_center_guard

import os
MIN_NET_RR = 1.5 if os.getenv("LBANK_OBSERVER_MIN_NET_RR")=="1.5" else 1.8


def ema_series(values, n):
    if len(values) < n:
        return []
    result = [statistics.mean(values[:n])]
    for x in values[n:]:
        result.append(result[-1] + 2.0 / (n + 1) * (x-result[-1]))
    return result


def direction(x, tolerance=0):
    return 1 if x > tolerance else -1 if x < -tolerance else 0


def rows_for(snap, name):
    f = snap.get("intervals", {}).get(name, {})
    n = f.get("consecutive_latest_bars", 0)
    return f.get("bars", [])[-n:] if n and f.get("status") == "fresh" else []


def dmi(rows, n=14):
    if len(rows) < n+1:
        return {}
    tr, pd, md = [], [], []
    for a,b in zip(rows, rows[1:]):
        up, down = b[2]-a[2], a[3]-b[3]
        tr.append(max(b[2]-b[3], abs(b[2]-a[4]), abs(b[3]-a[4])))
        pd.append(up if up > max(down,0) else 0)
        md.append(down if down > max(up,0) else 0)
    sums = [sum(x[:n]) for x in (tr,pd,md)]
    di, dx, adx = [], [], []
    for i in range(n-1,len(tr)):
        if i >= n:
            sums = [s-s/n+x[i] for s,x in zip(sums,(tr,pd,md))]
        p,m = (100*s/sums[0] if sums[0] else 0 for s in sums[1:])
        di.append((p,m))
        dx.append(100*abs(p-m)/(p+m) if p+m else 0)
        if len(dx) == n:
            adx.append(statistics.mean(dx))
        elif len(dx) > n:
            adx.append((adx[-1]*(n-1)+dx[-1])/n)
    p,m = di[-1]
    return {"plus_di":p,"minus_di":m,"spread":p-m,
            "spread_slope":p-m-(di[-4][0]-di[-4][1]) if len(di)>=4 else None,
            "adx":adx[-1] if adx else None,
            "adx_slope":adx[-1]-adx[-4] if len(adx)>=4 else None}


def ichimoku(rows):
    def mid(n, offset=0):
        if len(rows)<n+offset:
            return None
        w=rows[len(rows)-n-offset:len(rows)-offset]
        return (max(r[2] for r in w)+min(r[3] for r in w))/2
    a,b,c=mid(9,26),mid(26,26),mid(52,26)
    return {"tenkan":mid(9),"kijun":mid(26),
            "cloud_a":(a+b)/2 if a is not None and b is not None else None,
            "cloud_b":c,"tenkan_slope":mid(9)-mid(9,3) if len(rows)>=12 else None,
            "kijun_slope":mid(26)-mid(26,3) if len(rows)>=29 else None}


def frame_evidence(rows):
    n=len(rows)
    result={"count":n,"ready":False,"votes":{},"score":None}
    if n<35:
        return result
    c=[r[4] for r in rows]
    e9,e21,e50,e200=[ema_series(c,k) for k in (9,21,50,200)]
    mac=[a-b for a,b in zip(ema_series(c,12)[14:],ema_series(c,26))]
    sig=ema_series(mac,9)
    hist=[a-b for a,b in zip(mac[8:],sig)]
    slope=lambda x:x[-1]-x[-4] if len(x)>=4 else None
    bb=[statistics.mean(c[-20:]),statistics.mean(c[-23:-3])]
    width=[4*statistics.pstdev(c[-20:]),4*statistics.pstdev(c[-23:-3])]
    ichi=ichimoku(rows); dm=dmi(rows)
    regime=macd_zone(mac[-1],sig[-1])
    votes={
        "ma":direction(e9[-1]-e21[-1]) if direction(e9[-1]-e21[-1])==direction(slope(e9)) else 0,
        "macd":regime,
        "bb":direction(bb[0]-bb[1]) if direction(c[-1]-bb[0])==direction(bb[0]-bb[1]) else 0,
        "ichimoku":direction(ichi["tenkan"]-ichi["kijun"]),
        "dmi":direction(dm["spread"])
    }
    if ichi["cloud_a"] is not None and ichi["cloud_b"] is not None:
        lo,hi=sorted((ichi["cloud_a"],ichi["cloud_b"]))
        cloud=1 if c[-1]>hi else -1 if c[-1]<lo else 0
        if cloud and votes["ichimoku"]!=cloud:
            votes["ichimoku"]=0
    prior=rows[-7:-3]; recent=rows[-3:]
    result.update(ready=True,close=c[-1],last_start=rows[-1][0],votes=votes,
                  score=sum(votes.values()),ema9=e9[-1],ema21=e21[-1],
                  ema50=e50[-1] if e50 else None,ema200=e200[-1] if e200 else None,
                  ema9_slope=slope(e9),ema21_slope=slope(e21),
                  macd_line=mac[-1],macd_signal=sig[-1],macd_zone=regime,macd_hist=hist[-1],
                  macd_line_slope=slope(mac),macd_hist_slope=slope(hist),
                  bb_mid=bb[0],bb_mid_slope=bb[0]-bb[1],bb_width=width[0],bb_width_slope=width[0]-width[1],
                  ichimoku=ichi,dmi=dm,cloud_ready=ichi["cloud_b"] is not None,
                  high=max(r[2] for r in rows[-12:]),low=min(r[3] for r in rows[-12:]),
                  higher_low=min(r[3] for r in recent)>=min(r[3] for r in prior),
                  lower_high=max(r[2] for r in recent)<=max(r[2] for r in prior),
                  reclaim_up=c[-1]>max(c[-4:-1]),reclaim_down=c[-1]<min(c[-4:-1]))
    return result


def _evaluate_structural_trend(snap, previous=None):
    f={k:frame_evidence(rows_for(snap,k)) for k in ("1m","3m","5m","15m","1h","4h")}
    a,b=f["5m"],f["15m"]
    macro_ready=all(f[k].get("cloud_ready") for k in ("1h","4h"))
    macro_score=sum(f[k]["score"]*w for k,w in (("1h",2),("4h",3)) if f[k].get("ready"))
    macro=direction(macro_score) if macro_ready else None
    macro_constraint=macro_reference(f, macro_ready, macro)
    result={"frames":f,"macro_direction":macro,"macro_ready":macro_ready,
            "direction":0,"forming_direction":0,"preferred_direction":0,
            "phase":"insufficient_history","invalidation":None,"episode":None,"ready":False}
    if not a["ready"] or not b["ready"]:
        return result
    stamp=a["last_start"]+300
    prev=previous or {}
    if prev.get("stamp")==stamp and prev.get("ready"):
        # A forming 1m candle cannot flip an existing swing thesis.
        return dict(prev,frames=f,macro_direction=macro,macro_ready=macro_ready)
    prev=prev if 0 < stamp-prev.get("stamp",0) <= 300 else {}
    active=prev.get("direction",0)
    invalid=prev.get("invalidation")
    close=a["close"]
    early=[]; strong=[]
    for d in (1,-1):
        structure=a["higher_low"] if d==1 else a["lower_high"]
        reclaim=a["reclaim_up"] if d==1 else a["reclaim_down"]
        dm=a["dmi"]
        spread_slope=dm.get("spread_slope") or 0
        adx_slope=dm.get("adx_slope")
        improving=(d*a["macd_hist"]>0 and d*(a["macd_line_slope"] or 0)>0
                   and d*(b["macd_hist_slope"] or 0)>0)
        if structure and reclaim and improving and (d*spread_slope>0 or
                (adx_slope is not None and adx_slope<0)):
            early.append(d)
        if (d*a["score"]>=(4 if macro_constraint==-d else 3) and d*b["score"]>=(3 if macro_constraint==-d else 1) and d*a["ema9_slope"]>0
                and d*a["macd_line_slope"]>0 and d*dm["spread"]>0):
            strong.append(d)
    early=early[0] if len(early)==1 else 0
    strong=strong[0] if len(strong)==1 else 0
    phase="undetermined"; forming=0
    prev_side=prev.get("preferred_direction",active)
    breached=bool(prev_side and invalid is not None and prev_side*(close-invalid)<=0)
    if breached:
        active=0; invalid=None; phase="invalidated"
    if active:
        if strong==-active:
            # Consecutive distinct closed five-minute reversals; one noisy
            # bar cannot replace the previous direction without invalidation.
            if prev.get("opposite_evidence")==strong and stamp-prev["stamp"]==300:
                active=strong; invalid=None; phase="confirmed"
            else:
                forming=strong; active=0; invalid=None; phase="reversal_forming"
        elif early==-active:
            forming=early; active=0; invalid=None; phase="reversal_forming"
        elif active*a["score"]<1 or active*(a["macd_hist_slope"] or 0)<0:
            phase="correction"
        else:
            phase="confirmed"
    elif prev.get("forming_direction") and not breached:
        d=prev["forming_direction"]
        if strong==d:
            active=d; phase="confirmed"
        elif strong==-d and prev.get("opposite_evidence")==strong and stamp-prev["stamp"]==300:
            active=strong; phase="confirmed"
        else:
            # A forming trend may consolidate before confirmation. Do not
            # flip back on one opposing score while its structure survives.
            forming=d
            phase="reversal_forming" if d*a["macd_line_slope"]>0 and strong!=-d else "forming_correction"
    elif strong:
        active=strong; phase="confirmed"
    elif early:
        forming=early; phase="reversal_forming"
    preferred=forming or active
    if preferred:
        structural=a["low"] if preferred==1 else a["high"]
        # The invalidation is tied to confirmed five-minute structure, not
        # the latest tick or the individual order stop.
        old=prev.get("invalidation") if prev.get("preferred_direction")==preferred else None
        if old is not None and not breached and preferred*(close-old)>0:
            invalid=max(old,structural) if preferred==1 else min(old,structural)
        else:
            invalid=structural
    else:
        invalid=None
    episode=(prev.get("episode") if preferred and prev.get("preferred_direction")==preferred
             and not breached else stamp if preferred else None)
    return dict(result,ready=True,stamp=stamp,direction=active,forming_direction=forming,
                preferred_direction=preferred,phase=phase,invalidation=invalid,
                episode=episode,opposite_evidence=strong if strong and strong!=preferred else 0)


def evaluate_trend(snap, previous=None, quote=None):
    previous = previous or {}
    state = previous.get("structural_state", previous)
    structural = _evaluate_structural_trend(snap, state)
    return apply_center_guard(guard_trend(structural, quote), previous)


def derive_three_minute(snap):
    """Use only fully sealed, contiguous one-minute groups."""
    source=rows_for(snap,"1m")
    groups={}
    for r in source:
        groups.setdefault(r[0]//180*180,[]).append(r)
    end=snap["intervals"]["1m"].get("last_close_epoch")
    if not end:
        return
    end=end//180*180
    bars=[]
    for t,g in sorted(groups.items()):
        if t+180>end or [r[0] for r in g]!=[t,t+60,t+120]:
            continue
        bars.append([t,g[0][1],max(r[2] for r in g),min(r[3] for r in g),
                     g[-1][4],sum(r[5] for r in g),sum(r[6] for r in g)])
    count=0
    for r in reversed(bars):
        if r[0]!=end-(count+1)*180: break
        count+=1
    snap["intervals"]["3m"]={"bars":bars,"consecutive_latest_bars":count,
          "status":"fresh" if count else "stale_or_missing","last_close_epoch":end if count else None,
          "source":"sealed_native_1m_derived_3m"}


def target_levels(snap, d, entry):
    """Historical pivots and retracement levels known before the entry.
    Near barriers are not automatically executable targets or permission
    to leap over them. Extension targets stay conditional.
    """
    levels=[]; k=2 if d==1 else 3
    for tf,limit in (("5m",48),("15m",48),("1h",48),("4h",48)):
        bars=rows_for(snap,tf)[-limit:]
        if len(bars)<8: continue
        for i in range(2,len(bars)-2):
            x=bars[i][k]
            if all(d*(x-bars[j][k])>0 for j in (i-2,i-1,i+1,i+2)):
                levels.append((x,tf+"_pivot"))
        ex=(max if d==1 else min)(r[k] for r in bars)
        levels.append((ex,tf+"_extreme"))
        if tf!="5m":
            for n in (12,24):
                if len(bars)<n: continue
                w=bars[-n:]; lo=min(r[3] for r in w); hi=max(r[2] for r in w)
                for p in (.236,.382,.5,.618,.786):
                    levels.append((lo+(hi-lo)*p,tf+"_fib"))
    return sorted([(x,label) for x,label in levels if d*(x-entry)>0],
                  key=lambda z:d*(z[0]-entry))


def conditional_plan(report,snap,trend,net):
    """Risk-screened swing observation. Never an execution signal."""
    audit = {}
    report["setup_audit"] = audit

    def reject(reason):
        audit["reason"] = reason
        return None

    d=trend.get("preferred_direction",0)
    if not d or not trend.get("ready") or not report.get("ready"):
        return reject("direction_or_data")
    if trend["phase"] not in ("confirmed","reversal_forming"):
        return reject("phase")
    depth=report.get("depth") or {}
    e=depth.get("ask" if d==1 else "bid")
    if not e or not math.isfinite(e) or e<=0: return reject("quote")
    one=rows_for(snap,"1m"); five=rows_for(snap,"5m")
    if len(one)<5 or len(five)<5: return reject("history")
    atr1=report["frames"]["1m"].get("atr14")
    atr5=report["frames"]["5m"].get("atr14")
    if not atr1 or not atr5: return reject("atr")
    if abs(e-report["quote"])>max(atr1,.0005*e): return reject("quote_distance")
    base=trend["frames"]["5m"]
    # A closed 5m reclaim or a completed 1m continuation is required;
    # an old observation may not be chased at a much worse quote.
    last=one[-1]; prior=one[-4:-1]
    watch=(max(r[2] for r in prior) if d==1 else min(r[3] for r in prior))
    continuation=d*(last[4]-watch)>0 and d*(e-watch)>0
    reclaim=base["reclaim_up"] if d==1 else base["reclaim_down"]
    audit["trigger"] = "continuation" if continuation else "reclaim" if reclaim else "none"
    missing_trigger = not continuation and not (reclaim and d*(e-five[-1][4])>=-atr1
            and abs(e-five[-1][4])<=atr5)
    if abs(e-last[4])>atr1: return reject("late_quote")
    # Use the recent five-minute structural pivot; keep the existing
    # 0.6% price-risk ceiling and all fee/slippage/funding assumptions.
    floor=max(2*atr1,atr5,e*.0005)
    local=(min(r[3] for r in five[-3:]) if d==1 else max(r[2] for r in five[-3:]))
    raw=min(local-e*.0002,e-floor) if d==1 else max(local+e*.0002,e+floor)
    s=(math.floor if d==1 else math.ceil)(raw*10)/10
    loss=-net(d,e,s,True)
    audit.update(direction=d, entry=e, stop=s, episode=trend.get("episode"))
    if missing_trigger:
        return reject("trigger")
    if not (0<d*(e-s)<=e*.006 and loss>0): return reject("stop_width")
    levels=target_levels(snap,d,e)
    if not levels: return reject("no_levels")
    nearest=levels[0][0]
    near_t=(math.floor if d==1 else math.ceil)((nearest-d*e*.00015)*10)/10
    nearest_rr=net(d,e,near_t)/loss
    audit.update(first_barrier=nearest, nearest_rr=round(nearest_rr, 4))
    chosen=[]
    for x,source in levels:
        if source.startswith("5m"): continue
        t=(math.floor if d==1 else math.ceil)((x-d*e*.00015)*10)/10
        rr=net(d,e,t)/loss
        if d*(t-e)<=0 or rr<MIN_NET_RR: continue
        if chosen and d*(t-chosen[-1]["price"])<max(atr5*.75,e*.002): continue
        chosen.append({"price":t,"net_rr":rr,"source":source})
        if len(chosen)==3: break
    if not chosen: return reject("no_eligible_target")
    audit["target"] = chosen[0]["price"]
    audit["reason"] = "eligible" if nearest_rr >= MIN_NET_RR else "first_barrier"
    obstacles=[]
    for x,source in levels:
        if d*(x-chosen[0]["price"])>=0: break
        if not obstacles or abs(x-obstacles[-1])>=max(atr1*.5,e*.0005):
            obstacles.append(round(x,1))
    return {"type":"C" if d==1 else "B","direction":d,"watch":round(watch,1),
            "entry":e,"stop":s,"target1":chosen[0]["price"],
            "target2":chosen[1]["price"] if len(chosen)>1 else None,
            "target3":chosen[2]["price"] if len(chosen)>2 else None,
            "net_rr":chosen[0]["net_rr"],"targets":chosen,"intermediate_barriers":obstacles,
            "nearest_barrier":round(nearest,1),"protection_watch":round(nearest,1),
            "invalidation":s,"trend_invalidation":trend["invalidation"],
            "macro_ready":trend["macro_ready"],"macro_direction":trend["macro_direction"],"episode":trend["episode"],
            "nearest_net_rr":nearest_rr,"extension_net_rr":chosen[0]["net_rr"],
            "status":"conditional_swing_observation" if d*(near_t-e)>0 and nearest_rr>=MIN_NET_RR
                     else "blocked_by_nearest_barrier","triggered":True,
            "formal_entry":False,"orders":False,
            "conditional_on_barrier_breaks":True}
