"""BTC follow-up alerts. Persisted in Observer.last_move, no account access."""
from datetime import datetime, timezone, timedelta
from math import isfinite, floor, ceil
import logging, sys
import lbank_decision as decision_v2
import lbank_pressure as pressure
import lbank_hist_flow as hist_flow
import lbank_priority
import lbank_transition
import lbank_alert_audit as alerts

LOG=logging.getLogger("btc_follow")
KEY="follow300_v1"
LOG.info("BTC_EXIT_POLICY_V3 adaptive=true retry=verified_miss")
LOG.info("BTC_STAIRS_V1 conditional_only=true")
LOG.info("BTC_STACKED_BREAK_V1 conditional_only=true")
LOG.info("BTC_SEQUENCE_POLICY_V2 conditional_only=true retry_short_room=true closed_turn=true")
MIN_TARGET_DISTANCE = 130
LOG.info("BTC_TARGET_DISTANCE min_usdt=%d", MIN_TARGET_DISTANCE)
RR_FLOOR = 1.5
INVALID_TARGET = "목표가 진입 방향과 불일치"
LOG.info("BTC_PREBREAK_DIAGNOSTIC_V3 shadow_only=true")
RR_REFERENCE = 1.8  # Display only. Eligibility uses the unrounded first-target ratio.
LOG.info("BTC_EARLY_TURN_ENABLED closed_break=True min_volume=1.25 first_barrier=True")
LOG.info("BTC_STAIRS_RISK_V2 buffer=1.25ATR target=net_floor_capped")
LOG.info("BTC_ORIGIN_STRUCTURE_V1 conditional_only=true")
LOG.info("BTC_RR_POLICY floor=%s reference=%s target=first", RR_FLOOR, RR_REFERENCE)

def rr_band(rr):
    if not isfinite(rr) or rr < RR_FLOOR:
        return "below"
    return "flex" if rr < RR_REFERENCE else "standard"

KST=timezone(timedelta(hours=9))

def label(d):
    return "롱" if d==1 else "숏"

def valid(x):
    return isinstance(x,(float,int)) and isfinite(x) and x>0

def edge(r,d):
    b=r.get("depth") or {}
    q=r["quote"]
    e=b.get("ask" if d==1 else "bid")
    if valid(e) and valid(q) and abs(e-q)<=q*.0005:
        return max(e,q) if d==1 else min(e,q)

def bound_targets(r,s,*,log_cap=True):
    """Tighten only. Recheck pending plans as volatility and barriers move."""
    q=r["quote"]
    d=s["d"]
    atr=r["frames"]["1m"].get("atr14")
    if not valid(atr) or not valid(q):return
    # BTC USDT distances. Stay inside both the ATR budget and absolute cap.
    first=min(500.,max(300.,7*atr))
    second=min(750.,max(450.,10*atr))
    third=min(1000.,max(600.,13*atr))
    levels={s["t1"]}
    if valid(s.get("t3")):levels.add(s["t3"])
    pivots=(r.get("history") or {}).get("pivots") or {}
    for v in pivots.get("above" if d==1 else "below",[]):
        if valid(v) and d*(v-q)>0:
            levels.add(round(v-d*q*.00015,1))
    if valid(s.get("t2")):levels.add(s["t2"])
    k="swing_high" if d==1 else "swing_low"
    for tf in ("5m","15m"):
        frame=r["frames"].get(tf) or {}
        v=frame.get(k)
        if frame.get("status")=="fresh" and valid(v) and d*(v-q)>0:
            levels.add(round(v-d*q*.00015,1))
    for zone in (r.get("history") or {}).get("resistance" if d==1 else "support",[]):
        v=zone[0 if d==1 else 1]
        if valid(v) and d*(v-q)>0:
            levels.add(round(v-d*q*.00015,1))
    ordered=sorted(levels,key=lambda x:d*x)
    limit=q+d*first
    cap=(floor(round(limit*10,8)) if d==1 else ceil(round(limit*10,8)))/10
    s["t1"]=min((ordered[0],cap),key=lambda x:d*x)
    s["t2"]=next(
        (v for v in ordered if d*(v-s["t1"])>=atr and d*(v-q)<=second),None)
    s["t3"]=next((v for v in ordered if d*(v-s["t2"])>=atr and
                  d*(v-q)<=third),None) if s["t2"] is not None else None
    if s["t1"]==cap and log_cap:
        LOG.info("BTC_TARGET_CAP side=%s quote=%s atr=%s first=%s second=%s",d,q,atr,cap,s["t2"])


def start(r,d,*,log_cap=True):
    f=r["frames"]
    one=f["1m"]
    g=f["15m"]
    k="swing_high" if d==1 else "swing_low"
    level=g.get(k)
    q=r["quote"]
    if g.get("status")!="fresh" or not valid(level) or not valid(q):return None
    h=r.get("history") or {}
    levels=[level] if d*(level-q)>0 else []
    levels.extend(x for x in h.get("pivots",{}).get("above" if d==1 else "below",[]) if valid(x) and d*(x-q)>0)
    for zone in h.get("resistance" if d==1 else "support",[]):
        x=zone[0 if d==1 else 1]
        if valid(x) and d*(x-q)>0:levels.append(x)
    five=f.get("5m") or {}
    extra=five.get(k)
    if five.get("status")=="fresh" and valid(extra) and d*(extra-q)>0:
        levels.append(extra)
    levels=sorted(set(levels),reverse=d<0)
    if not levels:return None
    targets=[round(x-d*q*.00015,1) for x in levels]
    atr=one.get("atr14")
    if not valid(atr):return None
    ref=one.get("vwap20")
    if not valid(ref) or d*(q-ref)<=0:ref=q
    stop=round(ref-d*atr,1)
    plan=dict(d=d,at=r["at"],stop=stop,t1=targets[0],t2=next((t for t in targets[1:] if d*(t-targets[0])>=atr),None),phase="wait")
    bound_targets(r,plan,log_cap=log_cap)
    return plan

LOG.info("IMPULSE_POLICY enabled=true closed_1_3_5=true conditional_only=true")


def prebreak_diagnostic(r,d):
    """Independent, non-executable comparison of a future one-minute swing break.

    No forecast, no sender, no position or trend mutation. Even when a
    higher-timeframe filter blocks a side, keep its price/risk evidence.
    """
    f=r["frames"]; tr=r.get("trend") or {}; one=f["1m"]
    h=r.get("history") or {}; q=r.get("quote"); atr=one.get("atr14")
    scores={}
    for k in ("1m","3m","5m","15m","1h"):
        tf=tr.get("frames",{}).get(k,{})
        score=tf.get("score")
        if (f.get(k,{}).get("status")!="fresh" or not tf.get("ready")
                or not isinstance(score,(int,float)) or not isfinite(score)):
            return {"blocks":["data"]}
        scores[k]=score
    if (d not in (-1,1) or not r.get("ready") or not tr.get("ready")
            or not all(valid(v) for v in (q,atr,one.get("close"),one.get("vwap20")))
            or not 0<=r["at"]-one["last_close_epoch"]<35
            or not all(isinstance(h.get(k),list) for k in ("support","resistance"))
            or not isinstance(h.get("pivots"),dict)):
        return {"blocks":["data"]}
    key="swing_high" if d==1 else "swing_low"
    level=one.get(key)
    bid,ask=(r.get("depth") or {}).get("bid"),(r.get("depth") or {}).get("ask")
    if not all(valid(v) for v in (level,bid,ask)) or not 0<ask-bid<=q*.0005 or not edge(r,d):
        return {"blocks":["book_or_level"]}
    blocks=[]
    if d*scores["15m"]<0 or d*scores["1h"]<0:blocks.append("higher_opposite")
    if tr.get("guard_reason") or tr.get("center_guard_reason"):blocks.append("trend_guard")
    if tr.get("center_direction")!=d:blocks.append("center")
    if min(d*scores[k] for k in ("1m","3m"))<1:blocks.append("timing")
    if d*scores["5m"]<2:blocks.append("5m_alignment")
    if r.get("signal_conflict") or alerts.opposing(r,d)[0]:blocks.append("opposite")
    if d*(q-one["vwap20"])<=0:blocks.append("vwap")
    volume=one.get("volume_multiple")
    if not isinstance(volume,(int,float)) or not isfinite(volume) or volume<1:blocks.append("volume")
    if not 0<=d*(level-q)<=atr:blocks.append("distance")
    # Use the same structural boundary rule as the existing transition route.
    # If that rule cannot confirm a nearby band, the diagnostic remains blocked.
    boundary=lbank_transition.boundary(r,d,level)
    if boundary is None:
        blocks.append("boundary")
    else:
        level=boundary
    trigger=d*ceil((d*level+max(5,.15*atr,ask-bid))*10)/10
    worst=d*ceil((d*trigger+min(10,.15*atr))*10)/10
    if d*(trigger-edge(r,d))<=0:blocks.append("crossed")
    zones=h["resistance" if d==1 else "support"]
    if any(z[0]<=trigger<=z[1] for z in zones):blocks.append("inside_zone")
    stop=round(level-d*atr,1)
    plan=start(dict(r,quote=trigger),d,log_cap=False)
    # Record leading momentum without making every oscillator a veto.
    macd_turn=[k for k in ("1m","3m","5m","15m")
               if d*((f[k].get("macd") or {}).get("hist") or 0)<0
               and d*((f[k].get("macd") or {}).get("delta") or 0)>0]
    wt=one.get("wt") or {}
    ppo=one.get("ppo") or {}
    diag={"blocks":blocks,"trigger":trigger,"stop":stop,
          "macd_approaching":macd_turn,"wt_cross":wt.get("cross"),
          "ppo_delta":round(ppo["delta"],5) if isinstance(ppo.get("delta"),(int,float)) and isfinite(ppo["delta"]) else None}
    if not plan:
        blocks.append("no_target")
        return diag
    target=plan["t1"]; room=d*(target-worst)
    risk=d*(worst-stop); loss=risk+.0007*worst+.0008*stop
    gain=room-.0007*worst-.0008*target
    if room<=0:blocks.append("invalid_target")
    elif room<MIN_TARGET_DISTANCE:blocks.append("short_room")
    if not 0<risk<=worst*.006 or d*(q-stop)<=0:blocks.append("risk")
    rr=gain/loss if loss>0 else None
    if rr is None or rr<RR_FLOOR:blocks.append("net_rr")
    diag.update(target=target,room=round(room,1),rr=round(rr,3) if rr is not None else None)
    return diag


def impulse_evidence(r, d, level):
    """Neutral 15m only. A strong closed break may lead the slow histogram."""
    f = r["frames"]
    tf = r["trend"]["frames"]
    one = f["1m"]
    if not valid(level) or not valid(one.get("atr14")) or not valid(r.get("quote")):
        return False
    if tf["15m"].get("score") != 0:
        return False
    for k,minimum in (("1m",2.5),("3m",1.5),("5m",1.5)):
        score=tf[k].get("score")
        hist=(f[k].get("macd") or {}).get("hist")
        vol=f[k].get("volume_multiple")
        if not (valid(vol) and vol>=minimum and valid(d*score if isinstance(score,(int,float)) else None)
                and d*score>=4 and isinstance(hist,(int,float)) and valid(d*hist)):
            return False
    if not valid(one.get("close")) or min(d*(v-level) for v in (one["close"],r["quote"])) < .15*one["atr14"]:
        return False
    book=r.get("depth") or {}
    bid,ask=book.get("bid"),book.get("ask")
    return valid(bid) and valid(ask) and 0<ask-bid<=bid*.0005


def early_turn(r):
    """Evaluate a closed three-bar break independently of slow direction notices."""
    plans=[p for p in r.get("plans",()) if p.get("triggered") and p.get("type") in ("B","C")]
    if len(plans)!=1 or not r.get("ready") or r.get("signal_conflict"):
        return None,"no_unique_break"
    p=plans[0]
    d=p["direction"]
    if d != (1 if p["type"]=="C" else -1):
        return None,"direction"
    f=r["frames"]
    tr=r.get("trend") or {}
    tf=tr.get("frames",{})
    if any(not tf.get(k,{}).get("ready") or f.get(k,{}).get("status")!="fresh"
           for k in ("1m","3m","5m","15m","1h")):
        return None,"history"
    allowed=(None,"countertrend_not_confirmed","center_countertrend")
    if any(tr.get(k) not in allowed for k in ("guard_reason","center_guard_reason")):
        return None,"guard"
    impulse=impulse_evidence(r,d,p.get("watch"))
    if tr.get("timing_direction")==-d or (tr.get("center_direction") not in (-1,1) and
            not (impulse and tr.get("center_direction")==0)):
        return None,"conflict"
    if not (impulse or tr.get("center_direction")==-d or d*(tf["1h"].get("score") or 0)<0):
        return None,"normal_route"
    for k in ("1m","3m","5m","15m","1h"):
        score=tf[k].get("score")
        if not isinstance(score,(int,float)) or not isfinite(score):
            return None,"missing_score"
    if min(d*tf[k]["score"] for k in ("1m","3m","5m"))<3 or d*tf["15m"]["score"] < -1:
        return None,"momentum"
    one=f["1m"]
    q=r["quote"]
    level=p.get("watch")
    if not all(valid(v) for v in (level,q,one.get("close"),one.get("atr14"),one.get("volume_multiple"))):
        return None,"invalid"
    if min(d*(v-level) for v in (one["close"],q))<=0 or abs(q-one["close"])>one["atr14"]:
        return None,"lost_break"
    if not valid(one.get("vwap20")) or d*(one["close"]-one["vwap20"])<=0:
        return None,"close_vwap"
    if one["volume_multiple"]<1.25:
        return None,"volume"
    leading=False
    approach=False
    can_lead=hist_flow.leading(f,d) and d*tf["15m"]["score"]>=0
    for k in ("5m","15m"):
        hist=(f[k].get("macd") or {}).get("hist")
        vwap=f[k].get("vwap20")
        if not isinstance(hist,(int,float)) or not isfinite(hist) or not valid(vwap) or d*(q-vwap)<=0:
            return None,"confirmation"
        if d*hist<=0:
            if k=="15m" and impulse:
                leading=True
            elif can_lead and (f[k].get("macd") or {}).get("sustained")==d:
                approach=True
            else:
                return None,"confirmation"
    if leading:
        LOG.info("IMPULSE_CHECK side=%s quote=%s level=%s hist15=%s",d,q,level,hist)
    if not isinstance(r.get("history"),dict) or not all(k in r["history"] for k in ("support","resistance")) or not valid(p.get("stop")) or d*(q-p["stop"])<=0:
        return None,"risk_data"
    s=start(r,d)
    if not s:
        return None,"no_target"
    # Keep the wider structural stop and cap the target at the first obstacle.
    s["stop"]=min((s["stop"],p["stop"]),key=lambda v:d*v)
    levels=[p.get("nearest_barrier"),f["5m"].get("swing_high" if d==1 else "swing_low")]
    for zone in r["history"].get("resistance" if d==1 else "support",[]):
        if zone[0]<=q<=zone[1]:
            return None,"inside_zone"
        levels.append(zone[0 if d==1 else 1])
    for v in levels:
        if valid(v) and d*(v-q)>0:
            s["t1"]=min((s["t1"],round(v-d*q*.00015,1)),key=lambda x:d*x)
    if not valid(s["stop"]) or not valid(s["t1"]):
        return None,"invalid_geometry"
    if leading or (impulse and not (tr.get("center_direction")==-d or d*tf["1h"]["score"]<0)):
        s["impulse"]=True
        LOG.info("IMPULSE_RISK side=%s room=%.1f stop_pct=%.3f",d,d*(s["t1"]-q),100*d*(q-s["stop"])/q)
    if approach:s["macd_lead"]=True
    s.update(t2=None,t3=None,early=True)
    return s,"detected"

def first_exit(r,d,worst,stop,target):
    """Only shorten an eligible target. Never widen risk or skip a barrier."""
    one=r["frames"]["1m"]
    atr=one["atr14"]
    h=r.get("history") or {}
    macd=r["frames"]["5m"].get("macd") or {}
    aligned=h.get("direction")==d and (h.get("pressure_of_7") or 0)>=5
    accelerating=d*(macd.get("delta") or 0)>0 and d*(macd.get("hist") or 0)>0
    burst=aligned and accelerating and one["volume_multiple"]>=1.5
    # Volatility budgets are soft. Cost-adjusted RR is a hard constraint.
    cap=min(400,4*atr) if burst else min(300,3*atr) if aligned else min(220,2.5*atr)
    loss=d*(worst-stop)+.0007*worst+.0008*stop
    required=(d*worst+.0007*worst+RR_FLOOR*loss)/(d-.0008)
    distance=max(MIN_TARGET_DISTANCE,cap,d*(required-worst))
    proposed=d*ceil((d*worst+distance)*10)/10
    gain=d*(proposed-worst)-.0007*worst-.0008*proposed
    if d*(target-proposed)>0 and gain/loss>=RR_FLOOR and d*(proposed-worst)>=MIN_TARGET_DISTANCE:
        return proposed
    return target


def retry_allowed(prev,r,d,level,atr):
    """One fresh approach after a verified miss, never replay a stale trigger."""
    if not prev or not all(k in prev for k in ("at","level","trigger")) or prev.get("outcome")!="untouched" or prev.get("renewed"):return False
    if prev.get("d")!=d or not 180<=r["at"]-prev["at"]<900:return False
    if abs(level-prev["level"])>=.5*atr:return False
    one=r["frames"]["1m"]
    rows=one.get("volume_window") or []
    if len(rows)!=6 or any(len(x)!=3 or not all(valid(v) for v in x) for x in rows):return False
    c,v,w=zip(*rows)
    return (c[-1]==one["close"] and one["last_close_epoch"]>prev["at"]+120
            and d*(c[-1]-c[-2])>0 and d*(c[-2]-c[-3])>0
            and d*(level-c[-1])>=0 and d*(level-c[-1])<=.5*atr
            and d*(level-prev["trigger"])<=0 and d*(r["quote"]-prev["trigger"])<0
            and d*(w[-1]-w[-3])>0 and v[-1]>=1 and sum(min(x,2) for x in v[-3:])>=3
            and all(d*(x-prev["trigger"])<0 for x in c[-3:]))


def assess(r,s,*,early=False,coil=False):
    d=s["d"];q=r["quote"];now=r["at"];f=r["frames"]
    trigger=s.get("trigger")
    if trigger is not None:
        if d*(trigger-q)<=0:return "end","trigger_passed"
        q=trigger
        r=dict(r,quote=q)
    bound_targets(r,s)
    stop=s["stop"];t=s["t1"];one=f["1m"]
    if now-s["at"]>=900:return "end","15분 관찰 만료"
    if not valid(one.get("atr14")) or not valid(q) or one.get("status")!="fresh" or not 0<=now-one["last_close_epoch"]<35:return "wait","최신 시세 확인 중"
    if d*(q-stop)<=0 or d*(one["close"]-stop)<=0:return "end","무효화 가격 이탈"
    if d*(t-q)<=0:return "end",INVALID_TARGET
    if d*(t-q)<MIN_TARGET_DISTANCE:return "end",f"1차 목표까지 {MIN_TARGET_DISTANCE}달러 미만"
    for zone in (r.get("history") or {}).get("resistance" if d==1 else "support",[]):
        barrier=zone[0 if d==1 else 1]
        if zone[3]=="contested" and 0<d*(barrier-q)<d*(t-q):return "end","목표 앞 주요 매물대 확인"
    if not r.get("ready"):return "wait","연속봉 부족"
    if any(f.get(k,{}).get("status")!="fresh" for k in ("3m","5m","15m")):return "wait","마감봉 부족"
    tr=r.get("trend") or {}
    def vote(k):
        frame=tr.get("frames",{}).get(k,{})
        return d*(frame.get("score") or 0) if frame.get("ready") else 0
    if tr.get("center_direction")==-d and vote("15m")<=-3:return "end","15분·중심 추세 반대"
    if all((f.get(k,{}).get("macd") or {}).get("sustained")==-d for k in ("5m","15m")):
        return "wait","5·15분 MACD 동반 약화"
    # Do not enter on zero-line context while both faster frames deteriorate.
    def adverse(k):
        m=f[k].get("macd") or {}
        return (m.get("zone")==d and d*m.get("hist",0)<0 and d*m.get("delta",0)<0)
    if adverse("5m") and adverse("15m"):
        return "wait","5·15분 MACD 역방향 격차 확대"
    ranked=s.get("priority") and trigger is not None
    if not ranked:
        if min(vote("1m"),vote("3m"))<1:return "wait","1·3분 방향 미일치"
        if not early and (vote("5m")<2 or vote("15m")<1):return "wait","5·15분 추세 확인 중"
    if not tr.get("frames",{}).get("1h",{}).get("ready"):return "wait","1시간 추세 자료 부족"
    if not early and (tr.get("guard_reason") or tr.get("center_guard_reason") or tr.get("center_direction")!=d or vote("1h")<0):return "wait","상위 추세 확인 중"
    quiet=early and ranked and s["priority"].get("transition") and s["priority"].get("quiet") in ("pullback","compression","stairs")
    floor_volume=.20 if quiet else 1
    if coil and quiet and trigger is not None:
        # clearance_setup validated the original quote before projecting entry.
        floor_volume=0
    if not valid(one.get("volume_multiple")) or one["volume_multiple"]<floor_volume or not valid(one.get("vwap20")) or d*(q-one["vwap20"])<=0:return "wait","거래량·VWAP 미충족"
    e=trigger if trigger is not None else edge(r,d)
    if not e:return "wait","호가 확인 중"
    worst=(ceil((e+d*min(10,one["atr14"]*.15))*10) if d>0 else floor((e+d*min(10,one["atr14"]*.15))*10))/10
    if d*(t-worst)<=0:return "wait",INVALID_TARGET
    if d*(t-worst)<MIN_TARGET_DISTANCE:return "wait",f"호가 반영 후 {MIN_TARGET_DISTANCE}달러 미달"
    risk=d*(worst-stop)
    if not 0<risk<=worst*.006 or d*(q-stop)<one["atr14"]*.75:return "wait","손절폭 부적합"
    loss=risk+.0006*(worst+stop)+.0002*stop+.0001*worst
    gain=d*(t-worst)-.0006*(worst+t)-.0002*t-.0001*worst
    rr=gain/loss
    band=rr_band(rr)
    LOG.info("BTC_FIRST_RR direction=%d net=%.5f band=%s",d,rr,band)
    if band=="below":return "wait",f"예상 순손익비 {RR_FLOOR} 미달"
    return "pass",entry_message(s,q,worst,rr)


def entry_message(s,q,worst,rr):
    d,stop,t=s["d"],s["stop"],s["t1"]
    band=rr_band(rr)
    note=f" · {RR_REFERENCE} 미만" if band=="flex" else ""
    lo,hi=sorted([round(q,1),worst])
    second=f'{s["t2"]:,.1f}' if s["t2"] else "미확인"
    third=f' / 3차 {s["t3"]:,.1f}' if s.get("t3") else ""
    return (f"진입 검토 {lo:,.1f}~{hi:,.1f} · 60초 유효\n손절·무효 {stop:,.1f} · 목표 1차 {t:,.1f} / 2차 {second}{third}\n"
                   f"남은 폭 {d*(t-worst):,.1f}달러 · 1차 예상 순손익비 {floor(rr*100)/100:.2f}배{note}\n범위 밖 추격 금지 · 자동주문 없음")

def price_notice(r,s,msg):
    """Reprice only after all eligibility and duplicate checks."""
    d,q,stop,t=s["d"],s["trigger"],s["stop"],s["t1"]
    worst=d*ceil((d*q+min(10,r["frames"]["1m"]["atr14"]*.15))*10)/10
    loss=d*(worst-stop)+.0007*worst+.0008*stop
    if loss<=0:return msg
    adjusted=first_exit(r,d,worst,stop,t)
    if adjusted==t:return msg
    rr=(d*(adjusted-worst)-.0007*worst-.0008*adjusted)/loss
    old=entry_message(s,q,worst,(d*(t-worst)-.0007*worst-.0008*t)/loss)
    if not msg.startswith(old):return msg
    revised=entry_message(dict(s,t1=adjusted),q,worst,rr)
    LOG.info("BTC_FIRST_EXIT_V3 original=%s adjusted=%s worst=%s stop=%s rr=%.5f",t,adjusted,worst,stop,rr)
    s["t1"]=adjusted
    return revised+msg[len(old):]


def stair_risk(plan,d,level,atr):
    """Buffer breakout noise, then cap TP1 without extending through resistance."""
    def outward(x):
        return (ceil(x*10) if d>0 else floor(x*10))/10
    stop=-outward(-level+d*1.25*atr)
    worst=outward(plan["trigger"]+d*min(10,.15*atr))
    loss=d*(worst-stop)+.0007*worst+.0008*stop
    required=(d*worst+.0007*worst+RR_FLOOR*loss)/(d-.0008)
    target=outward(worst+d*max(MIN_TARGET_DISTANCE,d*(required-worst)))
    plan["stop"]=stop
    if d*(plan["t1"]-target)>0:
        plan["t1"]=target


def stairs_setup(r,state,direction):
    """Trend continuation on a shallow pullback, conditional trigger only."""
    tr=r.get("trend") or {}
    tf=tr.get("frames",{})
    f=r["frames"]
    if not tr.get("ready") or not r.get("ready") or r.get("signal_conflict"):return None,"data"
    scores={}
    for k in ("1m","3m","5m","15m","1h"):
        v=tf.get(k,{})
        s=v.get("score")
        if not v.get("ready") or f.get(k,{}).get("status")!="fresh" or not isinstance(s,(float,int)) or not isfinite(s):return None,"data"
        scores[k]=s
    d=1 if scores["15m"]>0 else -1
    if min(d*scores["5m"],d*scores["15m"])<2 or d*scores["1h"]<1:return None,"higher"
    if (direction not in (None,d) or tr.get("center_direction") not in (0,d)
        or tr.get("macro_direction")==-d or tr.get("preferred_direction")==-d
        or tr.get("timing_direction")==-d or tr.get("phase")=="invalidated"
        or tr.get("center_guard_reason") not in (None,"center_unconfirmed")):return None,"conflict"
    guard=tr.get("guard_reason")
    if guard in ("opposing_closed_frames","countertrend_not_confirmed"):
        if tr.get("structural_direction")!=-d or tr.get("timing_direction")!=0:return None,"guard"
    elif guard not in (None,"center_unconfirmed") or tr.get("structural_direction")==-d:return None,"guard"
    one=f["1m"]
    h=r.get("history") or {}
    if not all(isinstance(h.get(k),list) for k in ("resistance","support")) or not isinstance(h.get("pivots"),dict):return None,"history"
    rows=one.get("volume_window") or []
    if len(rows)!=6 or any(len(x)!=3 or not all(valid(v) for v in x) for x in rows):return None,"window"
    close,vol,vwap=zip(*rows)
    q=r["quote"]
    atr=one.get("atr14")
    if not all(valid(x) for x in (atr,q,one.get("vwap20"),one.get("volume_multiple"))) or close[-1]!=one.get("close") or abs(vol[-1]-one["volume_multiple"])>1e-6:return None,"window"
    c=[d*x for x in close]
    if (d*(vwap[-1]-vwap[0])<=0 or min(d*q,c[-1])<d*one["vwap20"]-.65*atr
        or d*q-d*one["vwap20"]>2*atr or abs(q-close[-1])>atr*.5):return None,"extended"
    if vol[-1]<.2 or sum(vol[-3:])<1.2:return None,"volume"
    if (c[-1]<=c[-2] or min(c[-3:])<=min(c[:3]) or not any(c[i]<c[i-1] for i in range(1,5))
        or d*scores["3m"]<0 or d*scores["1m"]<0):return None,"pullback"
    wt=one.get("wt") or {}
    if (wt.get("cross")==-d and wt.get("extreme")) or any((f[k].get("macd") or {}).get("div")==-d for k in ("3m","5m")):return None,"divergence"
    if any(p.get("triggered") and p.get("direction")==-d for p in r.get("plans",())):return None,"opposite"
    level=d*max(max(c),d*one["vwap20"])
    if d*(level-q)<0:return None,"crossed"
    return breakout_setup(r,state,direction,transition=True,stairs=(d,level))

LOG.info("BTC_EXTENSION_V1 conditional_vwap_atr=3.0")


def extension_guard(one,plan):
    """Measure the proposed break, not the earlier decision quote."""
    trigger=plan.get("trigger")
    if trigger is None:return None
    atr,ref=one.get("atr14"),one.get("vwap20")
    if not all(valid(v) for v in (trigger,atr,ref)):return "extension_data"
    if plan["d"]*(trigger-ref)>=3*atr:return "extended_break"
    return None


def sustained_volume(one,d):
    rows=one.get("volume_window") or []
    if len(rows)<3:return False
    recent=rows[-3:]
    if any(not isinstance(row,(list,tuple)) or len(row)!=3 or
           not all(valid(x) for x in row) for row in recent):return False
    closes,vol,refs=zip(*recent)
    return (closes[-1]==one.get("close") and vol[-1]>=.75 and
            sum(min(v,2) for v in vol)>=3.75 and
            all(d*(b-a)>0 for a,b in zip(closes,closes[1:])) and
            all(d*(c-v)>0 for c,v in zip(closes,refs)) and d*(refs[-1]-refs[0])>0)


def sequence_side(state,r):
    """Four consecutive decision quotes. Only accepted alerts start cooldown."""
    t=r["frames"]["1m"].get("last_close_epoch")
    q=r.get("quote")
    if not valid(t) or not valid(q):
        state.pop("seq_quotes",None)
        return 0
    rows=state.get("seq_quotes",[])
    if rows and t<=rows[-1][0]:return 0
    if rows and t-rows[-1][0]!=60:rows=[]
    rows=state["seq_quotes"]=(rows+[[t,q]])[-4:]
    if len(rows)!=4 or t-state.get("seq_sent",-900)<900:return 0
    delta=q-rows[0][1]
    d=1 if delta>0 else -1
    return d if abs(delta)>=70 and all(d*(b[1]-a[1])>0 for a,b in zip(rows,rows[1:])) else 0


def closed_turn(r,d):
    """Early timing evidence for a future trigger, never a new trend vote."""
    frames=r["frames"]
    trend=r["trend"]
    if trend.get("phase")=="invalidated":
        return False
    four=trend["frames"].get("4h") or {}
    if (not four.get("ready") or (frames.get("4h") or {}).get("status")!="fresh"
            or not isinstance(four.get("score"),(int,float))
            or not isfinite(four["score"]) or d*four["score"]<0):
        return False
    # Faster histograms must already have turned. The 5m histogram may
    # still be approaching zero for two consecutive completed candles.
    for k in ("1m","3m","5m","15m","1h"):
        mac=(frames.get(k) or {}).get("macd") or {}
        if (not all(isinstance(mac.get(key),(int,float)) and isfinite(mac[key])
                    for key in ("hist","delta")) or mac.get("div")==-d
                or mac.get("sustained")==-d or d*mac["delta"]<=0):
            return False
        if k in ("1m","3m","15m") and d*mac["hist"]<=0:
            return False
        if k=="5m" and d*mac["hist"]<=0 and mac.get("sustained")!=d:
            return False
    wt=frames["1m"].get("wt") or {}
    return not (wt.get("cross")==-d and wt.get("extreme"))


def sequence_setup(r,state,direction,d,*,checks=None):
    # B is evidence only. Require an unbroken future level and full risk assessment.
    tr=r.get("trend") or {}
    if (not r.get("ready") or not tr.get("ready") or r.get("signal_conflict")
            or direction not in (None,d) or tr.get("opposite_evidence")
            or tr.get("macro_direction")==-d):
        return None,"conflict"
    if any(tr.get(k) not in (None,"center_unconfirmed","center_countertrend","countertrend_not_confirmed")
           for k in ("guard_reason","center_guard_reason")):return None,"guard"
    h=r.get("history") or {}
    if not all(k in h for k in ("support","resistance","pivots")):return None,"history"
    frames=tr.get("frames") or {}
    def score(k):
        x=(frames.get(k) or {}).get("score")
        return d*x if isinstance(x,(int,float)) and isfinite(x) else -99
    if score("1m")<3:return None,"alignment"
    lagging=score("1h")<0 or score("15m")<=-3
    if lagging and not closed_turn(r,d):return None,"alignment"
    if checks is not None:checks["sequence_route"]="closed_turn" if lagging else "aligned"
    one=r["frames"]["1m"]
    if not valid(one.get("volume_multiple")):return None,"volume"
    shadow=one["volume_multiple"]<1.25
    if shadow:
        if lagging or score("5m")<3 or score("15m")<2 or not sustained_volume(one,d):
            return None,"volume"
        if checks is not None:checks["sequence_volume"]="sustained"
    if not valid(one.get("close")) or not valid(one.get("vwap20")) or d*(one["close"]-one["vwap20"])<=0:
        return None,"close_vwap"
    if any((r["frames"].get(k,{}).get("macd") or {}).get("div")==-d for k in ("3m","5m")):
        return None,"divergence"
    # Keep the same obstacles, central trend veto, freshness, cost and RR gates.
    plan,reason=breakout_setup(r,state,direction,transition=True,sequence=d)
    if shadow:
        # Collect evidence without emitting an unvalidated lower-volume entry.
        if checks is not None:
            checks["volume_shadow"]=(extension_guard(one,plan) or
                {k:plan[k] for k in ("trigger","stop","t1")}) if plan else reason
        return None,"volume"
    if plan and lagging:plan["priority"]["closed_turn"]=True
    return plan,reason


def weak_barrier(r,d,level,*,participation):
    """Find at most one isolated low-strength zone beyond the proposed break."""
    h=r["history"]
    side,pk=("resistance","above") if d==1 else ("support","below")
    near,far=(0,1) if d==1 else (1,0)
    atr=r["frames"]["1m"]["atr14"]
    if not participation or h.get("direction")!=d or (h.get("pressure_of_7") or 0)<6:
        return None
    zones=h[side]
    first=min((z for z in zones if d*(z[far]-level)>0),key=lambda z:d*z[near],default=None)
    if not first or first[2]!=1 or first[3]!="thin" or d*(first[near]-level)<=max(10,.3*atr):
        return None
    margin=max(5,.2*atr)
    lower,upper=first[0]-margin,first[1]+margin
    pivots=h["pivots"].get(pk,[])
    swing="swing_high" if d==1 else "swing_low"
    frames=r["frames"]
    protected=pivots+[frames.get(tf,{}).get(swing) for tf in ("3m","5m","15m","1h","4h")]
    pocs=[p["POC"] for p in (h.get("profiles") or {}).values()]
    overlapping=any(z!=first and z[0]<=upper and z[1]>=lower for z in zones)
    supported=any(valid(v) and lower<=v<=upper for v in protected)
    at_poc=any(z[0]<=upper and z[1]>=lower for z in pocs)
    # Three returned pivots can conceal a more distant pivot.
    pivot_covered=len(pivots)<3 or d*(pivots[-1]-first[far])>margin
    return first if pivot_covered and not (overlapping or supported or at_poc) else None


def structural_view(r,d,level,*,participation):
    """Retain strong structure even when a lone profile band may be traversable."""
    h=r["history"]
    side,pk=("resistance","above") if d==1 else ("support","below")
    near=0 if d==1 else 1
    swing="swing_high" if d==1 else "swing_low"
    frames=r["frames"]
    weak=weak_barrier(r,d,level,participation=participation)
    zones=[z for z in h[side] if z!=weak]
    pocs=[p["POC"] for p in (h.get("profiles") or {}).values()]
    strong=[frames[k].get(swing) for k in ("1h","4h") if frames.get(k,{}).get("status")=="fresh"]
    pivots=[*h["pivots"].get(pk,[]),*(z[near] for z in pocs),*(v for v in strong if valid(v))]
    return dict(r,history={**h,side:zones,"pivots":{**h["pivots"],pk:pivots}}),weak


def breakout_setup(r,state,direction,*,ranked=False,transition=False,stairs=None,sequence=None,trace=None):
    """Conditional only: quote must still be on the near side of a closed 5m level."""
    tr=r.get("trend") or {}
    d=tr.get("center_direction")
    if stairs:
        d,level=stairs
        why=dict(transition=True,quiet="stairs",thin=[])
    elif sequence:
        d=sequence
        why=dict(transition=True,sequence=True,thin=[],burst=False,quiet=None)
    elif transition:
        prepared,reason=lbank_transition.prepare(r,direction)
        if not prepared:return None,reason
        r,d,why=prepared
    elif (d not in (-1,1) or direction not in (None,d) or r.get("signal_conflict")
            or not tr.get("ready") or not r.get("ready") or tr.get("timing_direction")!=d
            or tr.get("preferred_direction")==-d or tr.get("macro_direction")==-d
            or tr.get("guard_reason") or tr.get("center_guard_reason")):
        return None,"trend"
    veto,fade=alerts.opposing(r,d)
    if veto:return None,"opposite"
    f=r["frames"]
    one=f["1m"]
    atr=one.get("atr14")
    q=r["quote"]
    key="swing_high" if d==1 else "swing_low"
    if not stairs:level=f["1m" if ranked or transition else "5m"].get(key)
    if fade and valid(level):level=max(level,fade)
    if not transition and valid(level) and valid(atr) and valid(q) and 0<=d*(level-q)<=atr:
        # If the proposed price is inside a band, require its far edge plus
        # buffer. Never remove the obstacle or buy/sell inside the band.
        zones=(r.get("history") or {}).get("resistance" if d==1 else "support",[])
        for z in sorted(zones,key=lambda z:d*z[0]):
            if z[0]<=level+d*max(5,.15*atr)<=z[1]:
                level=z[1 if d==1 else 0]
    original_zones=None
    if stairs:
        if not all(valid(v) for v in (q,level,atr,one.get("close"))):return None,"data"
        h=r.get("history") or {}
        if not all(k in h for k in ("resistance","support","pivots")):return None,"history"
        original_zones=h["resistance" if d==1 else "support"]
        aligned=min(d*tr["frames"][k]["score"] for k in ("5m","15m"))>=3
        recent=one["volume_window"][-3:]
        participation=aligned and sum(min(v,2) for _,v,_ in recent)>=1.5
        r,weak=structural_view(r,d,level,participation=participation)
        if weak:
            why["thin"]=[weak[:2]]
        if trace is not None:
            trace.update(initial_level=level,thin=why["thin"])
    # If a nearby swing would immediately invalidate the projected room,
    # require a break of the outer level too, then price the entire plan again.
    original_level=level
    if all(valid(v) for v in (q,level,atr,one.get("close"))) and 0<=d*(level-q)<=atr and d*(level-one["close"])>=0:
        nearby=[f.get(k,{}).get(key) for k in ("5m","15m")]
        nearby.extend(((r.get("history") or {}).get("pivots") or {}).get("above" if d==1 else "below",[]))
        for v in nearby:
            if valid(v) and d*(v-level)>0 and d*(v-q)<=atr:
                level=v
        if level!=original_level and not transition:
            level=lbank_transition.boundary(r,d,level)
            if level is None:return None,"distant_zone"
    if transition:
        if trace is not None:
            trace["candidate_level"]=level
        level=lbank_transition.boundary(r,d,level)
        if why.get("quiet"):
            review_level="near" if level is not None else "distant"
            LOG.info("BTC_QUIET_SETUP kind=%s side=%s ratio=%.3f level=%s",why["quiet"],d,one["volume_multiple"],review_level)
        if level is None:return None,"distant_zone"
    if not all(valid(v) for v in (atr,q,level,one.get("close"),one.get("volume_multiple"))):
        return None,"data"
    if not valid(one.get("vwap20")) or (not stairs and d*(q-one["vwap20"])<=0):return None,"vwap"
    if not 0<=d*(level-q)<=atr or d*(one["close"]-level)>0:
        return None,"not_near"
    limits=(("1m",0),("3m",0),("5m",1),("15m",1),("1h",0)) if ranked or transition else (("1m",1),("3m",2),("5m",2),("15m",1),("1h",0))
    for k,minimum in limits:
        tf=tr.get("frames",{}).get(k,{})
        score=tf.get("score")
        if (f.get(k,{}).get("status")!="fresh" or not tf.get("ready") or
                not isinstance(score,(int,float)) or not isfinite(score) or (not transition and d*score<minimum)):
            return None,"alignment"
    book=r.get("depth") or {}
    bid,ask=book.get("bid"),book.get("ask")
    if not (valid(bid) and valid(ask) and 0<ask-bid<=q*.0005 and edge(r,d)):
        return None,"book"
    h=r.get("history") or {}
    if not all(k in h for k in ("support","resistance")):
        return None,"history"
    if ranked:
        if max(d*tr["frames"][k]["score"] for k in ("1m","3m"))<2:return None,"timing"
        r,why=lbank_priority.rank(r,d)
        if not r:return None,why
    prev=state.get("break_notice") or {}
    if alerts.cooldown(prev,r["at"],d,level,atr) and not retry_allowed(prev,r,d,level,atr):
        return None,"cooldown"
    raw=level+d*max(5,.15*atr,ask-bid)
    trigger=(ceil(raw*10) if d==1 else floor(raw*10))/10
    if trace is not None:
        trace["trigger"]=trigger
    if d*(trigger-edge(r,d))<=0:return None,"already_crossed"
    zones=h["resistance" if d==1 else "support"] if original_zones is None else original_zones
    if any(z[0]<=trigger<=z[1] for z in zones):return None,"inside_zone"
    # Use the projected entry to locate the NEXT obstacle, never to fake a fill.
    if transition:r=lbank_transition.after_trigger(r,d,trigger,why)
    plan=start(dict(r,quote=trigger),d)
    if not plan:return None,"no_target"
    if ranked or transition:plan["priority"]=why
    plan.update(trigger=trigger,level=level,stop=round(level-d*atr,1))
    if stairs:stair_risk(plan,d,level,atr)
    if d*(q-plan["stop"])<=0:return None,"pre_invalid"
    stage,msg=assess(r,plan,early=transition)
    if trace is not None:
        trace.update(stop=plan["stop"],target=plan["t1"])
    if stage=="pass" and stairs and why.get("thin"):
        msg+="\n중간 약한 매물대 %s~%s 통과 가정" % tuple(why["thin"][0])
    if stage!="pass" and d*(plan["t1"]-trigger)<MIN_TARGET_DISTANCE:
        LOG.info("BTC_ROOM_CHECK at=%s side=%s trigger=%s target=%s stop=%s distance=%.1f unseeded=%s geometry=%s",r["at"],d,trigger,plan["t1"],plan["stop"],d*(plan["t1"]-trigger),bool(transition and why.get("unseeded")),
                 "invalid_target" if d*(plan["t1"]-trigger)<=0 else "short_room")
    if level!=original_level:
        LOG.info("BTC_OUTER_LEVEL side=%s original=%s level=%s trigger=%s result=%s",d,original_level,level,trigger,stage)
    return (plan,msg) if stage=="pass" else (None,msg)


LOG.info("BTC_CLEARANCE_V1 conditional_only=true")


LOG.info("BTC_COIL_V1 pressure_min=5 conditional_only=true")


def coil_evidence(r,d):
    """A tight pause followed by a new closing extreme, before a future break."""
    f=r["frames"]
    one=f["1m"]
    tr=r["trend"]
    atr=one["atr14"]
    rows=one["volume_window"]
    if tr.get("center_direction")!=d or any(d*tr["frames"][k]["score"]<1 for k in ("1h","4h")):return False
    if not all(d*tr["frames"][k]["score"]>=3 for k in ("1m","3m","5m","15m")):return False
    if not all(valid(d*f[k]["macd"]["delta"]) for k in ("1m","5m")):return False
    # Require participation on closed higher bars even when the last minute is quiet.
    if not all(valid(f[k].get("volume_multiple")) for k in ("5m","15m")):return False
    if min(f[k]["volume_multiple"] for k in ("5m","15m"))<.5 or max(
            f[k]["volume_multiple"] for k in ("5m","15m"))<1.5:return False
    if abs(rows[-1][2]-one["vwap20"])>.1:return False
    closes=[d*c for c,_,_ in rows]
    return (max(closes)-min(closes)<=2*atr and
            closes[-1]>max(closes[:-1]) and closes[-1]-closes[-2]>=.25*atr and
            d*(rows[-1][2]-rows[0][2])>0 and all(d*(c-v)>0 for c,_,v in rows[-3:]) and
            sum(min(v,2) for _,v,_ in rows)>=3 and
            d*(r["quote"]-one["close"])>=-.25*atr)


def clearance_setup(r,state,direction,trace,*,coil=False):
    """Continuation after a FUTURE break. Never modify shared history or trend."""
    tr=r["trend"]
    f=r["frames"]
    h=r.get("history") or {}
    if not all(k in h for k in ("direction","pressure_of_7","resistance","support","pivots")):return None,"history"
    d=tr.get("structural_direction")
    if (tr.get("phase")=="invalidated" or d not in (-1,1) or direction not in (None,d) or r.get("signal_conflict")
            or not r.get("ready") or not tr.get("ready") or tr.get("timing_direction")!=d
            or tr.get("preferred_direction")==-d or tr.get("opposite_evidence",0)
            or tr.get("center_direction") not in (0,d) or tr.get("macro_direction")==-d
            or any(tr.get(k) not in (None,"center_unconfirmed") for k in
                   ("guard_reason","center_guard_reason"))):
        return None,"structure"
    veto,fade=alerts.opposing(r,d)
    if veto:return None,"opposite"
    one=f["1m"]
    q=r["quote"]
    atr=one["atr14"]
    book=r.get("depth") or {}
    bid,ask=book.get("bid"),book.get("ask")
    if (not all(valid(x) for x in (q,atr,bid,ask,one["close"],one["vwap20"],one["volume_multiple"]))
            or not 0<ask-bid<=q*.0005 or not edge(r,d) or not edge(r,-d)
            or abs(one["close"]-q)>atr or not 0<=r["at"]-one["last_close_epoch"]<35):
        return None,"book_or_age"
    key="swing_high" if d==1 else "swing_low"
    swings=[]
    for tf,minimum in (("1m",2),("3m",2),("5m",3),("15m",2),("1h",1),("4h",-5)):
        frame=f[tf]
        vote=tr["frames"][tf]
        period={"1m":60,"3m":180,"5m":300,"15m":900,"1h":3600,"4h":14400}[tf]
        if frame.get("last_close_epoch")!=r["at"]//period*period:return None,"stale"
        score=vote.get("score")
        if (frame.get("status")!="fresh" or not vote.get("ready") or
                not isinstance(score,(int,float)) or not isfinite(score) or d*score<minimum
                or not valid(frame.get(key))):return None,"alignment"
        if tf!="1m":swings.append(frame[key])
        if tf in ("1m","3m","5m","15m"):
            m=frame["macd"]
            if m.get("div")==-d and not (coil and tf=="15m" and
                    valid(d*m["delta"]) and h["pressure_of_7"]>=6):
                return None,"momentum"
            if m.get("sustained")==-d or not valid(d*m["hist"]):
                return None,"momentum"
    if (h["direction"]!=d or not 5<=h["pressure_of_7"]<=7 or
            min(d*(x-one["vwap20"]) for x in (q,one["close"]))<=0 or
            not valid(d*one["obv_change20"])):return None,"pressure"
    wt=one.get("wt") or {}
    if wt.get("cross")==-d and wt.get("extreme"):return None,"opposite_extreme"
    window=one["volume_window"]
    if (len(window)!=6 or not all(len(row)==3 and all(valid(v) for v in row) for row in window)
            or window[-1][0]!=one["close"] or abs(window[-1][1]-one["volume_multiple"])>1e-6):
        return None,"window"
    moves=[d*(b[0]-a[0]) for a,b in zip(window,window[1:])]
    burst=(one["volume_multiple"]>=1.5 and sum(moves[-3:])>=atr and
           moves[-1]>0 and valid(d*one["macd"]["delta"]))
    steady=(sum(x>0 for x in moves)>=4 and sum(moves)>=atr and moves[-1]>0
            and all(d*(c-v)>0 for c,_,v in window[-3:])
            and sum(v for _,v,_ in window[-3:])>=3 and one["volume_multiple"]>=.75
            and h["pressure_of_7"]>=6 and valid(d*f["5m"]["macd"]["delta"]))
    if coil:
        if not coil_evidence(r,d):return None,"compression"
        burst=steady=False
    elif not (burst or steady):return None,"pace"
    if steady and not burst and d*(window[-1][2]-window[0][2])<=0:return None,"flat_vwap"
    trace.update(mode="coil" if coil else "burst" if burst else "steady",pressure=h["pressure_of_7"])
    side="resistance" if d==1 else "support"
    pk="above" if d==1 else "below"
    pivots=h["pivots"][pk]
    zones=h[side]
    if (not zones or not isinstance(pivots,list) or not all(valid(p) for p in pivots)
            or not h.get("profiles")):return None,"history"
    # Treat adjacent bands as one barrier. Even a high momentum reading
    # cannot place a trigger within a band or before a nearby swing.
    level=max([one[key],one["close"]]+([fade] if fade else []),key=lambda p:d*p)
    pad=max(5,.15*atr,ask-bid)
    near,far=(0,1) if d==1 else (1,0)
    protected=pivots+swings
    obstacles=[(p,p) for p in protected]
    for z in zones:
        if len(z)<4 or not valid(z[0]) or not valid(z[1]) or z[0]>=z[1]:return None,"zone"
        obstacles.append((z[near],z[far]))
    # Require clearance of nearby obstacles before considering a target.
    # Merge overlaps and allow a fresh test of the next close-by barrier.
    for a,b in sorted(obstacles,key=lambda x:d*x[0]):
        touching=d*(a-level)<=pad+.1
        reachable=0<d*(b-q)<.95*atr
        if (touching or reachable) and d*(b-level)>0:level=b
    trace["boundary"]=level
    if d*(level-q)>=atr:return None,"distant"
    if d*(level-q)<0:return None,"already_crossed"
    prev=state.get("break_notice")
    if alerts.cooldown(prev,r["at"],d,level,atr) and not retry_allowed(prev,r,d,level,atr):
        return None,"cooldown"
    raw=level+d*pad
    trigger=(ceil(raw*10) if d==1 else floor(raw*10))/10
    if d*(trigger-edge(r,d))<=0 or any(z[0]<=trigger<=z[1] for z in zones):
        return None,"crossed"
    weak=weak_barrier(r,d,trigger,participation=burst or steady)
    kept=[z for z in zones if z!=weak]
    if weak and not any(d*(z[near]-weak[far])>0 for z in kept):return None,"unconfirmed_target"
    if weak:
        trace["thin"]=weak[:2]
    view=dict(r,history={**h,side:kept,"pivots":{**h["pivots"],pk:protected}})
    plan=start(dict(view,quote=trigger),d)
    if not plan:return None,"no_target"
    if trace.get("thin") and not any(d*(p-trigger)>0 for p in protected+[z[near] for z in kept]):
        return None,"unconfirmed_target"
    plan.update(trigger=trigger,level=level,stop=round(level-d*atr,1),
                priority=dict(transition=True,quiet=None if burst else "stairs",
                              closed_turn=tr["center_direction"]==0,clearance=True))
    trace.update(trigger=trigger,target=plan["t1"],stop=plan["stop"],
                 room=round(d*(plan["t1"]-trigger),1))
    if d*(q-plan["stop"])<=0:return None,"pre_invalid"
    if coil:
        # Require an actual obstacle beyond the trigger, never a synthetic cap alone.
        if not any(d*(p-trigger)>0 and abs(plan["t1"]-(p-d*trigger*.00015))<.11
                   for p in protected+[z[near] for z in kept]):return None,"target_cap"
        if extension_guard(one,plan):return None,"extended_break"
        stage,msg=assess(view,plan,early=True,coil=True)
    else:
        stage,msg=assess(view,plan,early=True)
    if stage=="pass" and trace.get("thin"):
        msg+="\n중간 약한 매물대 %s~%s 통과 가정" % tuple(trace["thin"])
    return (plan,msg) if stage=="pass" else (None,msg)


def hint(r,d):
    s=start(r,d)
    if not s:return "대기 · 목표 또는 변동성 자료 부족"
    state,msg=assess(r,s)
    if state=="end":return "진입 제외 · "+msg
    if state=="pass":return "대기 · 다음 1분봉 지속 여부 확인"
    return "대기 · "+msg

def continuous_setup(r):
    """No momentum event required. Use only current aligned closed-bar evidence."""
    tr = r.get("trend") or {}
    d = tr.get("center_direction")
    if (not r.get("ready") or r.get("signal_conflict") or not tr.get("ready")
            or d not in (-1, 1) or tr.get("timing_direction") != d
            or tr.get("preferred_direction") == -d or tr.get("guard_reason")
            or tr.get("center_guard_reason")):
        return None, "trend"
    book = r.get("depth") or {}
    bid, ask = book.get("bid"), book.get("ask")
    if not (valid(bid) and valid(ask) and bid < ask and ask-bid <= bid*.0005):
        return None, "book"
    h = r.get("history") or {}
    if "support" not in h or "resistance" not in h:
        return None, "history"
    if any(p.get("triggered") and p.get("direction") == -d for p in r.get("plans",())):
        return None, "opposite_setup"
    candidate = start(r, d)
    if not candidate:
        return None, "no_target"
    stage, detail = assess(r, candidate)
    if stage != "pass":
        return None, detail
    candidate["continuous"] = True
    return candidate, detail


def update(o,r,bars=()):
    review={"checks":{},"ctx":None,"decision":"no_setup","side":0}
    try:
        if getattr(o,"path",None) and bars:
            import lbank_case_review as cases
            review["path"]=str(o.path)+".cases.sqlite3"
            review["ctx"]=cases.context(bars,r)
    except Exception:
        LOG.exception("CASE_CONTEXT_FAILED")
    try:
        return _evaluate(o,r,bars,review)
    except Exception:
        review["decision"]="error"
        raise
    finally:
        try:
            decision_v2.audit(r,review,sys.modules[__name__])
        except Exception:
            LOG.exception("BTC_DECISION_FAILED")
        try:
            if bars and r.get("history"):
                import lbank_retest_study
                lbank_retest_study.observe(o,r,bars)
        except Exception:
            LOG.exception("BTC_RETEST_PAPER_ERROR")
        if review["ctx"]:
            try:
                ctx=review["ctx"]
                cases.record(review["path"],ctx,review["decision"],0 if review["decision"]=="conditional_sent" else (review["side"] or ctx["side"]),review.get("stop"),review.get("target"))
            except Exception:
                LOG.exception("CASE_RECORD_FAILED")


def _track(o,r,bars,key):
    state=o.last_move
    now=r["at"]
    one=r["frames"]["1m"]
    s=state.get(key)
    if s and s.get("phase")=="pass" and s.get("ack"):

        # Only report levels seen after notification. Never infer an account fill.
        d=s["d"]
        stamp=datetime.fromtimestamp(s["passed"],KST).strftime("%H:%M:%S")
        values=[r["quote"]]
        for row in bars:
            if s.get("checked",s["passed"])<=row[0]<one["last_close_epoch"]:
                values.extend(row[2:4])
        hit=lambda x:any(d*(v-x)>=0 for v in values)
        stop=any(d*(v-s["stop"])<=0 for v in values)
        target=hit(s["t1"]) and not s.get("first")
        second=s.get("t2") and not s.get("second") and hit(s["t2"])
        third=s.get("t3") and hit(s["t3"])
        trend=r.get("trend") or {}
        reverse=trend.get("center_direction")==-d and trend.get("timing_direction")==-d
        if stop and (target or second or third):msg="목표·손절 모두 관측 · 순서 미확인"
        elif stop:msg=f'손절 기준 도달 · 신호 무효 {s["stop"]:,.1f}'
        elif third:msg=f'3차 목표 도달 {s["t3"]:,.1f}'
        elif second:msg=f'2차 목표 도달 {s["t2"]:,.1f}'
        elif target:msg=f'1차 목표 도달 {s["t1"]:,.1f}'
        elif reverse:msg="중심·단기 추세 반전"
        else:return
        from lbank_telegram_transport import ENTRY_ONLY
        ack=False if ENTRY_ONLY or key!=KEY else o.sender(f"[BTC {label(d)} | {stamp} KST 신호] {msg}\n현재 {r['quote']:,.1f} · 체결 여부는 거래소에서 확인")
        LOG.info("FOLLOW300_RESULT signal=%s ack=%s",stamp,bool(ack))
        if ENTRY_ONLY or key!=KEY or ack:
            if second and s.get("t3") and not (third or stop or reverse):
                s.update(first=True,second=True,checked=now)
            elif target and s.get("t2") and not (second or third or stop or reverse):
                s.update(first=True,checked=now)
            else:state.pop(key,None)
            o.save_trend_state()
        return


def origin_setup(r,state,direction,trace):
    """Independent closed-bar evidence. Only a future continuation can qualify."""
    tr=r["trend"]
    f=r["frames"]
    if not r.get("ready") or not tr.get("ready") or r.get("signal_conflict"):
        return None,"data"
    scores={}
    for k in ("1m","3m","5m","15m","1h"):
        x=tr["frames"][k]
        if not x.get("ready") or f[k]["status"]!="fresh" or not isfinite(x["score"]):
            return None,"data"
        scores[k]=x["score"]
    d=1 if scores["15m"]>0 else -1
    if (direction not in (None,d) or d*scores["15m"]<2 or d*scores["1h"]<1
        or d*scores["1m"]<2 or tr.get("macro_direction")==-d or tr.get("opposite_evidence")
        or tr.get("phase")=="invalidated" or tr.get("center_guard_reason") not in (None,"center_unconfirmed")
        or tr.get("guard_reason") not in (None,"center_unconfirmed","countertrend_not_confirmed")
        or any(p.get("triggered") and p.get("direction")==-d for p in r.get("plans",()))):
        return None,"conflict"
    one=f["1m"]
    rows=one.get("volume_window") or []
    if len(rows)!=6 or any(len(x)!=3 or not all(valid(v) for v in x) for x in rows):
        return None,"window"
    closes,vol,refs=zip(*rows)
    q,atr=r["quote"],one["atr14"]
    if (not all(valid(x) for x in (q,atr,one["vwap20"],one["volume_multiple"]))
        or closes[-1]!=one["close"] or abs(vol[-1]-one["volume_multiple"])>1e-6
        or abs(refs[-1]-one["vwap20"])>.1 or abs(q-closes[-1])>.5*atr):
        return None,"stale_window"
    c=[d*x for x in closes]
    if (d*(refs[-1]-refs[-3])<=0 or min(d*q,c[-1])<=d*refs[-1]
        or any((f[k].get("macd") or {}).get("div")==-d for k in ("3m","5m"))):
        return None,"fade"
    strength=sum(min(v,2) for v in vol[-3:])
    advance=c[-1]-c[-4]
    paths=[]
    if d*scores["5m"]<2 and c[-1]>c[-2]>c[-3] and advance>=atr and vol[-1]>=1:
        paths.append("turn")
    if d*scores["3m"]>=0 and c[-1]>max(c[:-1]) and advance>=.6*atr and strength>=2:
        paths.append("break")
    if (d*scores["5m"]>=2 and d*scores["3m"]>=0 and min(c[3:])>min(c[:3])
        and sum(b>a for a,b in zip(c,c[1:]))>=3 and c[-1]>c[-2]
        and d*(refs[-1]-refs[0])>0 and strength>=1.5 and advance>=.35*atr):
        paths.append("steps")
    minute=one["last_close_epoch"]
    if not 0<=r["at"]-minute<35:
        return None,"stale_minute"
    watch=state.get("origin_watch") or {}
    if (watch.get("side")==d and 0<minute-watch["start"]<=300
        and minute-watch["last"] in (0,60) and d*(q-watch["base"])>=0
        and c[-1]>=c[-2] and vol[-1]>=.2):
        paths.append("continuation")
        state["origin_watch"]=dict(watch,last=minute)
    elif paths and d*(q-refs[-1])<3*atr:
        state["origin_watch"]=dict(side=d,base=q,start=minute,last=minute)
    else:
        state.pop("origin_watch",None)
    if not paths:return None,"pattern"
    trace.update(paths=paths,side=d)
    if d*(q-refs[-1])>=3*atr:return None,"extended_quote"
    swing=one["swing_high" if d==1 else "swing_low"]
    if not valid(swing):return None,"level"
    level=d*max(d*q,max(c[-3:]),d*swing)
    if not valid(level):return None,"level"
    plan,msg=breakout_setup(r,state,direction,transition=True,stairs=(d,level),trace=trace)
    if not plan:return None,msg
    block=extension_guard(one,plan)
    if block:return None,block
    plan["priority"]["origin"]=paths
    return plan,msg


def protection_study(state,one,bars):
    """Post-window extremes only. No fill inference, orders or notifications."""
    study=state.get("exit_study_v3")
    if not study:return
    prev=state.get("break_notice") or {}
    if prev.get("at")!=study["at"] or prev.get("outcome") in ("untouched","gap"):
        state.pop("exit_study_v3",None)
        return
    if prev.get("outcome")!="possible":return
    end=one["last_close_epoch"]
    start=study["at"]//60*60+120
    if end<=start:return
    if end>start+3600:
        state.pop("exit_study_v3",None)
        return
    rows={b[0]:b for b in bars if start<=b[0]<end}
    d=study["d"]
    ref=study["worst"]
    favorable=adverse=0
    status="open"
    for t in range(start,end,60):
        b=rows.get(t)
        if not b or len(b)<4 or not valid(b[2]) or not valid(b[3]) or b[2]<b[3]:
            status="gap"
            break
        high,low=(b[2],b[3]) if d==1 else (b[3],b[2])
        favorable=max(favorable,d*(high-ref))
        adverse=max(adverse,d*(ref-low))
        hit=d*(high-study["target"])>=0
        stop=d*(low-study["stop"])<=0
        if hit or stop:
            status="ambiguous" if hit and stop else "target" if hit else "stop"
            break
    LOG.info("BTC_PROTECT_STUDY at=%s fill=unknown post_window=true mfe=%.1f mae=%.1f milestones=%s result=%s",
             study["at"],favorable,adverse,[v for v in (100,150,200) if favorable>=v],status)
    if status!="open" or end>=start+3600:state.pop("exit_study_v3",None)


def _evaluate(o,r,bars,review):
    state=o.last_move
    now=r["at"]
    one=r["frames"]["1m"]
    direction=state.get("direction") if o.last_momentum_notice==now else None
    conflict=r.get("signal_conflict",False)
    seq=sequence_side(state,r)
    if alerts.observe(state,one,bars):o.save_trend_state()
    if state.get("exit_study_v3"):
        try:
            protection_study(state,one,bars)
        except (ValueError,TypeError,KeyError,IndexError,ArithmeticError):
            LOG.warning("BTC_PROTECT_STUDY_INVALID")
            state.pop("exit_study_v3",None)
    s=state.get(KEY)
    for key in list(state):
        if isinstance(key,str) and key.startswith("follow_audit_"):
            if now-state[key]["passed"]>86400:
                state.pop(key)
                o.save_trend_state()
            else:
                _track(o,r,bars,key)
    if s and s.get("phase")=="pass" and s.get("ack"):
        _track(o,r,bars,KEY)
        if now-s["passed"]<600 and KEY in state:
            # Evaluate reversals even during duplicate suppression. Do not
            # send contradictory signals while the previous one is active.
            candidate,reason=breakout_setup(r,state,direction,transition=True)
            review["checks"]["transition"]="active_cooldown" if candidate else reason
            review.update(decision="tracking",side=s["d"])
            return
        if KEY not in state and now-s["passed"]<600 and (r.get("trend") or {}).get("structural_direction")!=-s["d"]:
            review.update(decision="tracking",side=s["d"])
            return
        if KEY in state:
            state["follow_audit_"+str(s["passed"])]=state.pop(KEY)
            o.save_trend_state()
        s=None
    if s and (s.get("phase")!="wait" or now-s["at"]>=900 or direction==-s["d"]):
        state.pop(KEY,None)
        o.save_trend_state()
        s=None
    if conflict:
        review["decision"]="conflict"
        return
    if state.get("follow_sent_minute")==now//60:
        review["decision"]="duplicate"
        return
    if not s and direction in (-1,1):
        s=start(r,direction)
        if s:state[KEY]=s
    stage,msg=assess(r,s) if s else ("wait","no_setup")
    if stage!="pass":
        review["checks"]["primary"]=msg
        try:
            turn,reason=early_turn(r)
            if turn and direction in (-1,1) and direction!=turn["d"]:
                turn,reason=None,"opposite_event"
            review["checks"]["early"]=reason
            if turn:
                result,detail=assess(r,turn,early=True)
                review["checks"]["early"]="pass" if result=="pass" else detail
                LOG.info("BTC_EARLY_TURN side=%s stage=%s reason=%s",turn["d"],result,
                         "qualified" if result=="pass" else detail)
                if result=="pass":
                    s,stage,msg=turn,result,detail
            elif reason!="no_unique_break":
                LOG.info("BTC_EARLY_SKIP reason=%s",reason)
        except (ValueError,TypeError,KeyError,IndexError,ArithmeticError):
            LOG.exception("BTC_EARLY_INVALID")
    if stage!="pass":
        candidate,detail=continuous_setup(r)
        review["checks"]["continuous"]="pass" if candidate else detail
        # Re-evaluate an obsolete target on fresh evidence only. Do not reset
        # expired or stopped trades, override conflicts or reverse a signal.
        if candidate and ((s and (s["d"]!=candidate["d"] or
                            msg not in (INVALID_TARGET,f"1차 목표까지 {MIN_TARGET_DISTANCE}달러 미만") or
                            s["d"]*(s["t1"]-r["quote"])>0 or
                            s["d"]*(s["t1"]-one["close"])>0))
                          or direction not in (None,candidate["d"])):
            candidate,detail=None,"protected_existing"
            review["checks"]["continuous"]=detail
        LOG.info("ENTRY_24H_CHECK minute=%s qualified=%s reason=%s",now//60,
                 bool(candidate),"pass" if candidate else detail)
        if candidate:
            review["refresh"]=bool(s or direction is not None)
            s,stage,msg=candidate,"pass",detail
    if review["ctx"]:
        try:
            p=pressure.detect(review["ctx"]["rows"],one)
            review["checks"]["pressure"]="absent"
            if p:
                review["pressure"]=p
                blocked=(stage=="pass" or direction==1 or
                         (s and (s["d"]!=-1 or stage=="end")) or
                         now-state.get("pressure_sent",-1000)<600)
                candidate,detail=(None,"existing_or_cooldown") if blocked else pressure.qualify(r,p,sys.modules[__name__])
                review["checks"]["pressure"]="pass" if candidate else detail
                if candidate:
                    s,stage,msg=candidate,"pass",detail
        except Exception:
            review["checks"]["pressure"]="invalid"
            LOG.exception("BTC_PRESSURE_ERROR")
    # A new conditional plan has its own trigger, stop and worst-price cost
    # calculation. A rejected market entry cannot supply any of its prices.
    room_rejection=msg in (INVALID_TARGET,f"1차 목표까지 {MIN_TARGET_DISTANCE}달러 미만",
        f"호가 반영 후 {MIN_TARGET_DISTANCE}달러 미달",
        f"예상 순손익비 {RR_FLOOR} 미달","목표 앞 주요 매물대 확인")
    if (stage!="pass" and (not s or (s["d"]==(r.get("trend") or {}).get("center_direction")
            and room_rejection))):
        candidate,detail=breakout_setup(r,state,direction)
        review["checks"]["breakout"]="pass" if candidate else detail
        if not candidate:
            candidate,detail=breakout_setup(r,state,direction,ranked=True)
            review["checks"]["priority"]=candidate["priority"] if candidate else detail
        if candidate:
            s,stage,msg=candidate,"pass",detail
    if stage!="pass" and (not s or (s["d"]==(r.get("trend") or {}).get("structural_direction")
            and (msg in ("상위 추세 확인 중","5·15분 추세 확인 중","1·3분 방향 미일치")
                 or room_rejection))):
        candidate,detail=breakout_setup(r,state,direction,transition=True)
        review["checks"]["transition"]=candidate["priority"] if candidate else detail
        if candidate:
            s,stage,msg=candidate,"pass",detail
    if stage!="pass" and (not s or stage=="wait" or room_rejection):
        candidate,detail=stairs_setup(r,state,direction)
        if candidate and s and candidate["d"]!=s["d"]:candidate,detail=None,"existing_opposite"
        review["checks"]["stairs"]="pass" if candidate else detail
        if candidate:s,stage,msg=candidate,"pass",detail
    # A market plan ending solely for lack of room can hide a same-side
    # breakout beyond a nearby obstacle. Re-price from scratch, never revive
    # an expired, invalidated or opposite plan.
    retry_room=stage=="end" and msg in (INVALID_TARGET,f"1차 목표까지 {MIN_TARGET_DISTANCE}달러 미만")
    if seq and stage!="pass" and (not s or (s["d"]==seq and (stage=="wait" or retry_room))):
        try:
            if retry_room:
                review["checks"]["sequence_retry_room"]=round(seq*(s["t1"]-r["quote"]),1)
            candidate,detail=sequence_setup(r,state,direction,seq,checks=review["checks"])
            review["checks"]["sequence"]="pass" if candidate else detail
            LOG.info("BTC_SEQUENCE_V2 minute=%s side=%s retry_room=%s route=%s result=%s",
                     one["last_close_epoch"],seq,retry_room,review["checks"].get("sequence_route","screen"),
                     review["checks"]["sequence"])
            if candidate:s,stage,msg=candidate,"pass",detail
        except (KeyError,TypeError,ValueError,ArithmeticError,IndexError):
            LOG.exception("BTC_SEQUENCE_INVALID")
    if stage!="pass" and (not s or ((room_rejection or msg=="상위 추세 확인 중")
            and s["d"]==(r.get("trend") or {}).get("structural_direction"))):
        trace={}
        review["checks"]["clearance"]=trace
        try:
            candidate,detail=clearance_setup(r,state,direction,trace)
            trace["result"]="pass" if candidate else detail
            if not candidate and detail in ("momentum","pace","flat_vwap"):
                alt={}
                review["checks"]["coil"]=alt
                candidate,detail=clearance_setup(r,state,direction,alt,coil=True)
                alt["result"]="pass" if candidate else detail
            if candidate:s,stage,msg=candidate,"pass",detail
        except (KeyError,TypeError,ValueError,ArithmeticError,IndexError,AttributeError):
            trace["result"]="incomplete"
            LOG.warning("BTC_CLEARANCE_INCOMPLETE at=%s",now,exc_info=True)
    if stage!="pass" and (not s or room_rejection):
        origin={}
        try:
            candidate,detail=origin_setup(r,state,s["d"] if s else direction,origin)
            origin["result"]="pass" if candidate else detail
            if candidate:s,stage,msg=candidate,"pass",detail
        except (KeyError,TypeError,ValueError,ArithmeticError,IndexError,AttributeError):
            origin["result"]="incomplete"
        review["checks"]["origin"]=origin
    # Record pressure before breakout separately from any executable plan.
    if stage!="pass":
        h=r.get("history") or {}
        d=h.get("direction")
        if d in (-1,1) and (h.get("pressure_of_7") or 0)>=5 and r.get("ready"):
            try:
                watch=start(r,d)
                if watch and valid(watch.get("t1")):
                    review["checks"]["prebreak_watch"]=dict(
                        side=d,pressure=h["pressure_of_7"],padded_barrier=watch["t1"],
                        room=round(d*(watch["t1"]-r["quote"]),1))
            except (KeyError,TypeError,ValueError,ArithmeticError,IndexError,AttributeError):
                review["checks"]["prebreak_watch"]="incomplete"
    if stage=="pass" and s and s.get("trigger") is not None:
        reason=extension_guard(one,s)
        if reason:
            review["checks"]["extension"]=reason
            review.update(decision="wait",side=s["d"])
            LOG.info("BTC_EXTENSION_BLOCK at=%s side=%s trigger=%s ref=%s atr=%s reason=%s",
                     now,s["d"],s["trigger"],one.get("vwap20"),one.get("atr14"),reason)
            return
    if stage=="pass":
        prev=state.get("break_notice") or {}
        if prev and 0<=now-prev["at"]<60:
            review.update(decision="duplicate",side=s["d"])
            review["checks"]["duplicate"]="conditional_still_valid"
            return
        for key,old in state.items():
            if not isinstance(key,str) or not key.startswith("follow_audit_"):continue
            reverse=old["d"]!=s["d"]
            fresh_turn=(s.get("priority") or {}).get("transition") and s.get("trigger")
            aligned=(r.get("trend") or {}).get("timing_direction")==s["d"] and (
                (r.get("trend") or {}).get("structural_direction")==s["d"])
            if (now-old["passed"]<600 or (reverse and not (fresh_turn or aligned))
                    or (not reverse and abs(s["t1"]-old["t1"])<one["atr14"])):
                review.update(decision="duplicate",side=s["d"])
                return
    if not s:return
    review.update(decision=stage,side=s["d"])
    LOG.info("FOLLOW300 state=%s direction=%s reason=%s",stage,s["d"],msg if stage!="pass" else "qualified")
    if stage=="end":state.pop(KEY,None)
    elif stage=="pass":
        stamp=datetime.fromtimestamp(now,KST).strftime("%H:%M:%S")
        state.pop(KEY,None)
        o.save_trend_state()
        title="단기 전환 조건 충족 · 상위 추세 역방향" if s.get("early") else "진입 조건 충족"
        if s.get("impulse"):
            title="조건부 진입 · 단기 돌파 · 15분 중립"
        if s.get("pressure"):
            title="조건부 진입 · 지지 압축" if s["pressure"]["phase"]=="compression" else "조건부 진입 · 지지 이탈 초기"
            review["pressure_entry"]=True
        if s.get("macd_lead"):
            title="조건부 진입 · MACD 전환 초기"
        if s.get("trigger"):
            title="조건부 · 저항 돌파 시" if s["d"]==1 else "조건부 · 지지 이탈 시"
            if (s.get("priority") or {}).get("closed_turn"):
                title+=" · 상위 추세 미확인"
            review["checks"]["trigger"]=s["trigger"]
            try:
                msg=price_notice(r,s,msg)
            except (KeyError,ValueError,TypeError,ArithmeticError,AttributeError):
                LOG.warning("BTC_EXIT_FALLBACK",exc_info=True)
        expires=datetime.fromtimestamp(now+60,KST).strftime("%H:%M:%S")
        body=msg.replace("진입 검토 ","진입가 검토 ").replace("손절·무효 ","손절가·무효 ").replace("목표 1차 ","목표가 1차 ")
        if s.get("pressure"):
            setup=s["pressure"]
            body+=f"\n지지 {setup['level']:,.1f} · 재접근 포함 {setup['visits']}회 · 변동폭 {setup['width_ratio']:.0%}로 축소"
            body+="\n고점 하락·반등 약화 · 범위 밖 진입 금지"
        review.update(stop=s["stop"],target=s["t1"])
        if review["ctx"]:
            try:
                import lbank_case_review as cases
                evidence=decision_v2.evidence(r)
                body+="\n추세 점수 기준 "+({1:"상승",-1:"하락",0:"혼조"}[evidence["bias"]])
                body+=" · 미확인 항목 "+str(len(evidence["missing"]))+"개(체결 CVD·청산 분포 포함)"
                body+=cases.note(review["ctx"],s["d"])
                body+=cases.indicators(r,s["d"])
                body+=cases.similar(review["path"],review["ctx"],s["d"])
            except Exception:
                LOG.exception("CASE_NOTE_FAILED")
        ack=o.sender(f"[BTC {label(s['d'])} | {title}] {stamp} KST\n"
                     f"우주심님 · LBank BTCUSDT · {expires}까지 유효\n{body}\n"
                     "마감봉 추세·거래량·VWAP 확인 · 체결 전 시세 확인")
        review["decision"]="sent" if ack else "delivery_failed"
        LOG.info("FOLLOW300_DELIVERY state=pass telegram=%s",bool(ack))
        if ack:
            if s.get("pressure"):state["pressure_sent"]=now
            state["follow_sent_minute"]=now//60
            if s.get("trigger"):
                if (s.get("priority") or {}).get("sequence"):state["seq_sent"]=one["last_close_epoch"]
                state["break_notice"]=alerts.notice(state.get("break_notice"),now,s)
                d=s["d"]
                worst=d*ceil((d*s["trigger"]+min(10,one["atr14"]*.15))*10)/10
                state["exit_study_v3"]=dict(at=now,d=d,worst=worst,stop=s["stop"],target=s["t1"])
                review["decision"]="conditional_sent"
                o.save_trend_state()
                return
            s.update(phase="pass",passed=now,ack=True)
            state[KEY]=s
    o.save_trend_state()
