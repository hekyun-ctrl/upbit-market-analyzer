"""Conservative alert diagnostics. Candle ranges never prove a fill."""
import logging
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


def missed_window(rows,events,now):
    """Classify a rolling five-minute move by calls made before its first bar."""
    start=now-300
    seq=[rows.get(start+i*60) for i in range(5)]
    if any(b is None for b in seq):return
    move=seq[-1][4]-seq[0][1]
    if abs(move)<300:return
    d=1 if move>0 else -1
    prior=[v for t,v in events if start-300<=t<start]
    if len(prior)!=5:return
    calls=[v for v in prior if v.get("state") in ("sent","conditional_sent") and v.get("side")==d]
    LOG.info("BTC_MOVE_CHECK start=%d move=%.1f prior_alerts=%d overlapping=true checks=%s",
             start,move,len(calls),prior[-1].get("checks"))
