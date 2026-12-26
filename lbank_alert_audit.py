"""Conservative alert diagnostics. Candle ranges never prove a fill."""
import logging
from collections import Counter
from math import isfinite

LOG=logging.getLogger("btc_alert_audit")


def observe(state,one,bars):
    prev=state.get("break_notice") or {}
    if "trigger" not in prev or "outcome" in prev:return False
    start=prev["at"]//60*60
    end=((prev["at"]+60)//60)*60
    if (one.get("last_close_epoch") or 0)<end+60:return False
    rows={b[0]:b for b in bars if start<=b[0]<=end}
    result="gap"
    if all(t in rows and all(isinstance(x,(float,int)) and isfinite(x) and x>0 for x in rows[t][2:4])
           and len(rows[t])>=4 and rows[t][2]>=rows[t][3] for t in range(start,end+1,60)):
        d=prev["d"]
        possible=any(d*(b[2 if d==1 else 3]-prev["trigger"])>=0 for b in rows.values())
        result="possible" if possible else "untouched"
    prev["outcome"]=result
    LOG.info("BTC_TRIGGER_REVIEW at=%s side=%s trigger=%s status=%s fill=unknown",prev["at"],prev["d"],prev["trigger"],result)
    return True


def cooldown(prev,now,d,level,atr):
    if not prev:return False
    age=now-prev["at"]
    same=prev["d"]==d
    # Only a proven miss may be replaced early. No identical level retry.
    if prev.get("outcome")=="untouched" and not prev.get("renewed"):
        if age>=180 and (not same or abs(level-prev["level"])>=.5*atr):
            return False
    return age<900 or (age<3600 and same and abs(level-prev["level"])<atr)


def notice(prev,now,s):
    return dict(at=now,d=s["d"],level=s["level"],trigger=s["trigger"],
                renewed=bool(prev and now-prev["at"]<900))


def opposing(r,d):
    # Only the unqualified one-bar fade can be superseded by a future
    # breakout through its watch price. Never overrule a confirmed break.
    fade=None
    for p in r.get("plans",()):
        if not p.get("triggered") or p.get("direction")!=-d:continue
        watch=p.get("watch")
        if (d!=1 or p.get("type")!="A" or p.get("status") not in
            ("insufficient_room_or_risk","barrier_too_close") or not isinstance(watch,(float,int))
            or not isfinite(watch) or watch<=0):return True,None
        fade=max(fade or 0,watch)
    return False,fade


def _range(row):
    if row is None or len(row)<4:return None
    high,low=row[2:4]
    if not all(isinstance(x,(int,float)) and isfinite(x) and x>0 for x in (high,low)) or high<low:return None
    return high,low


def conditional_outcome(rows,info,now):
    """Conservative candle-envelope classification, never a fill inference."""
    at=info.get("evaluated_at"); d=info.get("side")
    trigger=info.get("checks",{}).get("trigger")
    stop,target=info.get("stop"),info.get("target")
    if (not isinstance(at,(float,int)) or not isfinite(at) or d not in (-1,1)
            or not all(isinstance(x,(int,float)) and isfinite(x) and x>0 for x in (trigger,stop,target))
            or d*(trigger-stop)<=0 or d*(target-trigger)<=0):
        return "unknown","unknown"
    start=int(at)//60*60
    # Half-open validity [at, at+60). End exactly on a boundary excludes
    # the following bar; leave sub-minute ordering unconfirmed.
    end=(int(at+60-1e-6)//60+1)*60
    if now<end:return "unknown","unknown"
    activation=[_range(rows.get(t)) for t in range(start,end,60)]
    if not activation or any(v is None for v in activation):return "unknown","unknown"
    if not any(d*((hi if d==1 else lo)-trigger)>=0 for hi,lo in activation):
        return "untouched","not_applicable"
    def touches(pair):
        hi,lo=pair
        return d*((hi if d==1 else lo)-target)>=0,d*((lo if d==1 else hi)-stop)<=0
    if any(any(touches(pair)) for pair in activation):
        return "possible","unknown_window"
    for t in range(end,now,60):
        pair=_range(rows.get(t))
        if pair is None:return "possible","unknown_gap"
        tp,sl=touches(pair)
        if tp or sl:return "possible","ambiguous" if tp and sl else "target_first" if tp else "stop_first"
    return "possible","open"


def missed_window(rows,events,now):
    """Classify a rolling five-minute move by calls made before its first bar."""
    start=now-300
    seq=[rows.get(start+i*60) for i in range(5)]
    if any(b is None for b in seq):return
    move=seq[-1][4]-seq[0][1]
    if abs(move)<300:return
    d=1 if move>0 else -1
    prior_by_time={t:v for t,v in events if start-300<=t<start}
    expected=range(start-300,start,60)
    if any(t not in prior_by_time for t in expected):return
    prior=[prior_by_time[t] for t in expected]
    calls=[v for v in prior if v.get("state") in ("sent","conditional_sent") and v.get("side")==d]
    opposite=[v for v in prior if v.get("state") in ("sent","conditional_sent") and v.get("side")==-d]
    outcomes=Counter()
    for v in calls+opposite:
        if v["state"]=="conditional_sent":
            activation,exit_status=conditional_outcome(rows,v,now)
            outcomes[("same" if v["side"]==d else "opposite")+":"+activation+":"+exit_status]+=1
    probes=Counter()
    for v in prior:
        diag=v.get("prebreak_diag",{}).get(str(d))
        if not isinstance(diag,dict):probes["unknown"]+=1
        else:probes.update(diag.get("blocks",[]) or ["no_probe_block"])
    LOG.info("BTC_MOVE_CHECK start=%d move=%.1f prior_alerts=%d overlapping=true checks=%s opposite_alerts=%d conditional=%s probe_blocks=%s fill=unknown",
             start,move,len(calls),prior[-1].get("checks"),len(opposite),dict(outcomes),dict(probes))
