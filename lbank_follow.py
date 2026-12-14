"""BTC follow-up alerts. Persisted in Observer.last_move, no account access."""
from datetime import datetime, timezone, timedelta
from math import isfinite, floor, ceil
import logging

LOG=logging.getLogger("btc_follow")
KEY="follow300_v1"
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
    if gain<1.5*loss:return "wait","예상 순손익비 1.5 미달"
    lo,hi=sorted([round(q,1),worst])
    second=f'{s["t2"]:,.1f}' if s["t2"] else "미확인"
    return "pass",(f"진입 검토 {lo:,.1f}~{hi:,.1f} · 60초 유효\n손절·무효 {stop:,.1f} · 목표 1차 {t:,.1f} / 2차 {second}\n"
                   f"남은 폭 {d*(t-worst):,.1f}달러 · 예상 순손익비 {gain/loss:.2f}배\n범위 밖 추격 금지 · 자동주문 없음")

def hint(r,d):
    s=start(r,d)
    if not s:return "대기 · 목표 또는 변동성 자료 부족"
    state,msg=assess(r,s)
    if state=="end":return "진입 제외 · "+msg
    if state=="pass":return "대기 · 다음 1분봉 지속 여부 확인"
    return "대기 · "+msg

def update(o,r):
    state=o.last_move; now=r["at"]; s=state.get(KEY)
    direction=state.get("direction") if o.last_momentum_notice==now else None
    if s and now-s["at"]>1200:
        state.pop(KEY,None);s=None;o.save_trend_state()
    if s and now>s["at"] and s.get("phase")=="pass" and now-s["passed"]>=60:
        state.pop(KEY,None);o.save_trend_state();s=None
    if s and now>s["at"]:
        d=s["d"];stage,msg=assess(r,s)
        if direction==-d:stage,msg="end","반대 방향 급변"
        if s["phase"]=="pass":
            if stage=="pass":return
            stage,msg="end","조건 해제 · 미체결 진입 무효"
        LOG.info("FOLLOW300 state=%s direction=%s age=%s",stage,d,now-s["at"])
        if stage=="wait":return
        if stage=="pass":
            s.update(phase="pass",passed=now)
        else:state.pop(KEY,None)
        o.save_trend_state()
        title="진입 조건 충족" if stage=="pass" else "신규 진입 무효"
        if stage in ("end","pass"):
            stamp=datetime.fromtimestamp(now,KST).strftime("%H:%M:%S")
            ack=o.sender(f"[BTC {label(d)} | {title}] {stamp} KST\n{msg}")
            LOG.info("FOLLOW300_DELIVERY state=%s telegram=%s",stage,bool(ack))
            if not ack and stage=="pass":
                state.pop(KEY,None);o.save_trend_state()
        if direction!=-d:return
    if direction in (1,-1) and KEY not in state:
        s=start(r,direction)
        if s and assess(r,s)[0]!="end":
            state[KEY]=s;o.save_trend_state()
            LOG.info("FOLLOW300 armed direction=%s",direction)
