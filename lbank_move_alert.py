"""Closed minute alerts only. No API for orders or changes to formal entry status."""
import json
import logging
import math
import os
import urllib.request
import urllib.parse

LOG = logging.getLogger("lbank_move_alert")


def assess(report, floor):
    f=report["frames"]
    tr=report.get("trend") or {}
    if not report.get("ready") or any(f.get(k,{}).get("status")!="fresh" for k in ("1m","3m","5m","15m")):
        return None,"history"
    one=f["1m"]
    if not 0<=report["at"]-one["last_close_epoch"]<45:
        return None,"late"
    plans=[p for p in report["plans"] if p.get("triggered") and p["type"] in ("B","C")]
    if len(plans)!=1:
        return None,"no_break"
    p=plans[0]
    d=p["direction"]
    q=report["quote"]
    level=p["watch"]
    if d not in (-1,1) or not all(math.isfinite(x) and x>0 for x in (q,level,one["close"],one["atr14"])):
        return None,"invalid"
    if min(d*(q-level),d*(one["close"]-level))<=0 or abs(q-one["close"])>one["atr14"]:
        return None,"lost_level"
    def vote(k):
        z=tr.get("frames",{}).get(k,{})
        return (z.get("score") or 0)*d if z.get("ready") else 0
    # Risk-only: a violent break can precede the next closed 3m bar.
    if (vote("1m")>=4 and vote("15m")<=-3 and vote("5m")<=-2
            and (one.get("volume_multiple") or 0)>=1.25
            and min(d*(q-level),d*(one["close"]-level))>=one["atr14"]):
        return dict(kind="risk",d=d,level=level),"early_opposite_break"
    if vote("1m")<2 or vote("3m")<1:
        return None,"timing"
    book=report.get("depth") or {}
    e=book.get("ask" if d==1 else "bid")
    aligned=(tr.get("preferred_direction")==d and tr.get("center_direction")==d and
             not tr.get("guard_reason") and not tr.get("center_guard_reason") and
             vote("5m")>=1 and vote("15m")>=1 and vote("1h")>=0)
    if aligned and p.get("status")=="candidate_observation" and e and math.isfinite(e) and abs(q-e)<=q*.0005 and d*(e-level)>0:
        stop,t=p["stop"],p["target1"]
        loss=d*(e-stop)+.0006*(e+stop)+.0002*stop+.0001*e
        gain=d*(t-e)-.0006*(e+t)-.0002*t-.0001*e
        if 0<d*(e-stop)<=e*.006 and gain>=floor*loss:
            return dict(kind="setup",d=d,level=level,entry=e,stop=stop,target=t,rr=gain/loss),"qualified"
    if (one.get("volume_multiple") or 0)>=1.25 and d*(one["close"]-level)>=.25*one["atr14"] and (vote("5m")<0 or vote("15m")<0 or tr.get("center_direction")==-d):
        return dict(kind="risk",d=d,level=level),"opposite_break"
    if (vote("1m")>=3 and vote("3m")>=3 and vote("5m")>=2 and vote("15m")>=2
            and (one.get("volume_multiple") or 0)>=2
            and min(d*(q-level),d*(one["close"]-level))>=.5*one["atr14"]):
        return dict(kind="impulse",d=d,level=level),"volume_break"
    return None,"no_confirmed_room"


def render(ev,quote,stamp):
    d=ev["d"]
    move="상향 돌파" if d==1 else "하향 이탈"
    head=f'BTCUSDT {stamp} KST · {ev["level"]:,.1f} {move} · 현재 {quote:,.1f}'
    if ev["kind"]=="impulse":
        return "[거래량 급증] "+head+"\n1·3·5·15분 방향 일치 · 진입 조건 미확정 · 추격 주의"
    if ev["kind"]=="risk":
        return ("[숏 위험]" if d==1 else "[롱 위험]")+" "+head+"\n거래량 동반 역방향 움직임 · 신규 진입 신호 아님"
    return (("[단기 롱 후보] " if d==1 else "[단기 숏 후보] ")+head+
            f'\n호가 {ev["entry"]:,.1f} · 무효화 {ev["stop"]:,.1f} · 첫 목표 {ev["target"]:,.1f} · 예상 순R {ev["rr"]:.2f}'+
            "\n1분 마감 기준 · 다음 봉 재평가 · 진입 미확정 · 자동주문 없음")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def push(message):
    token,user=os.getenv("PUSHOVER_APP_TOKEN"),os.getenv("PUSHOVER_USER_KEY")
    if not token or not user:
        return "off"
    try:
        body=urllib.parse.urlencode(dict(token=token,user=user,message=message[:950],sound="pushover",ttl=120)).encode()
        with urllib.request.build_opener(NoRedirect()).open("https://api.pushover.net/1/messages.json",body,timeout=3) as r:
            return "ok" if json.load(r).get("status")==1 else "failed"
    except Exception:
        return "failed"


def deliver(sender,message):
    try:
        ack=bool(sender(message))
    except Exception:
        ack=False
    backup=push(message)
    LOG.info("MOVE_DELIVERY telegram=%s pushover=%s",ack,backup)
    return ack or backup=="ok"


def dispatch(observer,report,floor,stamp):
    ev,reason=assess(report,floor)
    now=report["at"]
    LOG.info("MOVE_EVAL at=%s reason=%s min_rr=%s",now,reason,floor)
    if not ev or report.get("swing_plan"):
        return False
    if observer.active_notice and (ev["kind"]!="risk" or observer.active_notice.get("direction")==ev["d"]):
        return False
    state=observer.last_move
    side=ev["d"]
    key=ev["kind"]+str(side)
    if now-state.get(key,0)<900 and state.get("direction")==side:
        return False
    if ev["kind"]!="setup" and state.get("direction")==side and now-observer.last_momentum_notice<300:
        return False
    if now-state.get("attempt_"+key,0)<60:
        return False
    state["attempt_"+key]=now
    from lbank_history import context
    import lbank_follow as follow
    note=follow.hint(report,side)
    message=render(ev,report["quote"],stamp)
    if ev["kind"]=="setup":
        message=f"[BTC {follow.label(side)} | {note}] {stamp} KST · 현재 {report['quote']:,.1f}"
    else:
        message+="\n"+follow.label(side)+" "+note
    if not deliver(observer.sender,message+context(report.get("history"))):
        return True
    state[key]=now
    state["direction"]=side
    observer.last_momentum_notice=now
    observer.save_trend_state()
    return True
