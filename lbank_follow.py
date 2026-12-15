"""BTC follow-up alerts. Persisted in Observer.last_move, no account access."""
from datetime import datetime, timezone, timedelta
from math import isfinite, floor, ceil
import logging

LOG=logging.getLogger("btc_follow")
KEY="follow300_v1"
RR_FLOOR = 1.5
RR_REFERENCE = 1.8  # Display only. Eligibility uses the unrounded first-target ratio.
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

def start(r,d):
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
        if zone[3]=="contested" and valid(x) and d*(x-q)>0:levels.append(x)
    levels=sorted(set(levels),reverse=d<0)
    if not levels:return None
    targets=[round(x-d*q*.00015,1) for x in levels]
    atr=one.get("atr14")
    if not valid(atr):return None
    ref=one.get("vwap20")
    if not valid(ref) or d*(q-ref)<=0:ref=q
    stop=round(ref-d*atr,1)
    return dict(d=d,at=r["at"],stop=stop,t1=targets[0],t2=next((t for t in targets[1:] if d*(t-targets[0])>=atr),None),phase="wait")

def assess(r,s):
    d=s["d"];q=r["quote"];now=r["at"];f=r["frames"]
    stop=s["stop"];t=s["t1"];one=f["1m"]
    if now-s["at"]>=900:return "end","15분 관찰 만료"
    if not valid(one.get("atr14")) or not valid(q) or one.get("status")!="fresh" or not 0<=now-one["last_close_epoch"]<35:return "wait","최신 시세 확인 중"
    if d*(q-stop)<=0 or d*(one["close"]-stop)<=0:return "end","무효화 가격 이탈"
    if d*(t-q)<300:return "end","1차 목표까지 300달러 미만"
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
    if min(vote("1m"),vote("3m"))<1:return "wait","1·3분 방향 미일치"
    if vote("5m")<2 or vote("15m")<1:return "wait","5·15분 추세 확인 중"
    if not tr.get("frames",{}).get("1h",{}).get("ready"):return "wait","1시간 추세 자료 부족"
    if tr.get("guard_reason") or tr.get("center_guard_reason") or tr.get("center_direction")!=d or vote("1h")<0:return "wait","상위 추세 확인 중"
    if (one.get("volume_multiple") or 0)<1 or not valid(one.get("vwap20")) or d*(q-one["vwap20"])<=0:return "wait","거래량·VWAP 미충족"
    e=edge(r,d)
    if not e:return "wait","호가 확인 중"
    worst=(ceil((e+d*min(10,one["atr14"]*.15))*10) if d>0 else floor((e+d*min(10,one["atr14"]*.15))*10))/10
    if d*(t-worst)<300:return "wait","호가 반영 후 300달러 미달"
    risk=d*(worst-stop)
    if not 0<risk<=worst*.006 or d*(q-stop)<one["atr14"]*.75:return "wait","손절폭 부적합"
    loss=risk+.0006*(worst+stop)+.0002*stop+.0001*worst
    gain=d*(t-worst)-.0006*(worst+t)-.0002*t-.0001*worst
    rr=gain/loss
    band=rr_band(rr)
    LOG.info("BTC_FIRST_RR direction=%d net=%.5f band=%s",d,rr,band)
    if band=="below":return "wait",f"예상 순손익비 {RR_FLOOR} 미달"
    note=f" · {RR_REFERENCE} 미만" if band=="flex" else ""
    lo,hi=sorted([round(q,1),worst])
    second=f'{s["t2"]:,.1f}' if s["t2"] else "미확인"
    return "pass",(f"진입 검토 {lo:,.1f}~{hi:,.1f} · 60초 유효\n손절·무효 {stop:,.1f} · 목표 1차 {t:,.1f} / 2차 {second}\n"
                   f"남은 폭 {d*(t-worst):,.1f}달러 · 1차 예상 순손익비 {floor(rr*100)/100:.2f}배{note}\n범위 밖 추격 금지 · 자동주문 없음")

def hint(r,d):
    s=start(r,d)
    if not s:return "대기 · 목표 또는 변동성 자료 부족"
    state,msg=assess(r,s)
    if state=="end":return "진입 제외 · "+msg
    if state=="pass":return "대기 · 다음 1분봉 지속 여부 확인"
    return "대기 · "+msg

def update(o,r,bars=()):
    state=o.last_move
    now=r["at"]
    one=r["frames"]["1m"]
    direction=state.get("direction") if o.last_momentum_notice==now else None
    conflict=r.get("signal_conflict",False)
    s=state.get(KEY)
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
        second=s.get("t2") and hit(s["t2"])
        trend=r.get("trend") or {}
        reverse=trend.get("center_direction")==-d and trend.get("timing_direction")==-d
        if stop and (target or second):msg="목표·손절 모두 관측 · 순서 미확인"
        elif stop:msg=f'손절 기준 도달 · 신호 무효 {s["stop"]:,.1f}'
        elif second:msg=f'2차 목표 도달 {s["t2"]:,.1f}'
        elif target:msg=f'1차 목표 도달 {s["t1"]:,.1f}'
        elif reverse:msg="중심·단기 추세 반전"
        else:return
        ack=o.sender(f"[BTC {label(d)} | {stamp} KST 신호] {msg}\n현재 {r['quote']:,.1f} · 체결 여부는 거래소에서 확인")
        LOG.info("FOLLOW300_RESULT signal=%s ack=%s",stamp,bool(ack))
        if ack:
            if target and s.get("t2") and not (second or stop or reverse):
                s.update(first=True,checked=now)
            else:state.pop(KEY,None)
            o.save_trend_state()
        return
    if s and (s.get("phase")!="wait" or now-s["at"]>=900 or direction==-s["d"]):
        state.pop(KEY,None)
        o.save_trend_state()
        s=None
    if conflict:return
    if not s:
        if direction not in (-1,1) or state.get("follow_sent_minute")==now//60:return
        s=start(r,direction)
        if not s:return
        state[KEY]=s
    stage,msg=assess(r,s)
    LOG.info("FOLLOW300 state=%s direction=%s reason=%s",stage,s["d"],msg if stage!="pass" else "qualified")
    if stage=="end":state.pop(KEY,None)
    elif stage=="pass":
        stamp=datetime.fromtimestamp(now,KST).strftime("%H:%M:%S")
        state.pop(KEY,None)
        o.save_trend_state()
        ack=o.sender(f"[BTC {label(s['d'])} | 진입 조건 충족] {stamp} KST\n{msg}\n마감봉 추세·거래량·VWAP 확인")
        LOG.info("FOLLOW300_DELIVERY state=pass telegram=%s",bool(ack))
        if ack:
            state["follow_sent_minute"]=now//60
            s.update(phase="pass",passed=now,ack=True)
            state[KEY]=s
    o.save_trend_state()
