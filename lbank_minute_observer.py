"""Read-only BTC perpetual observation. No orders or formal signal permissions."""
import json
import logging
import lbank_move_alert as move
import lbank_fast_watch as fast
import lbank_follow as follow
import lbank_history as history
import math
import os
import sqlite3
from pathlib import Path
from contextlib import closing
import statistics
import threading
import time
from datetime import datetime, timezone, timedelta

from lbank_setup_audit import missing_blocks, track
from lbank_market_read import snapshot, PERIODS, read_bars
from lbank_native_entry import wilder_rsi_series
from lbank_orderbook_shadow import extract_features
from lbank_telegram_transport import TelegramTransport
from lbank_zb.public import PublicClient
from lbank_trend_engine import evaluate_trend, derive_three_minute, conditional_plan, MIN_NET_RR

LOG = logging.getLogger("lbank_minute_observer")
POLICY = "minute_observer_v7_center_and_timing"
FEE, SLIP, FUNDING = .0006, .0002, .0001
KST = timezone(timedelta(hours=9))


def ema(values, n):
    if len(values) < n:
        return None
    a = statistics.mean(values[:n])
    for x in values[n:]:
        a += 2.0 / (n+1) * (x-a)
    return a


def atr(rows, n=14):
    if len(rows) <= n:
        return None
    tr = [max(b[2]-b[3], abs(b[2]-a[4]), abs(b[3]-a[4]))
          for a,b in zip(rows, rows[1:])]
    a = statistics.mean(tr[:n])
    for x in tr[n:]:
        a = (a*(n-1)+x)/n
    return a


def pivots(rows, index, high):
    return [i for i in range(2, len(rows)-2)
            if all((rows[i][index] > rows[j][index] if high else rows[i][index] < rows[j][index])
                   for j in (i-2,i-1,i+1,i+2))]


def divergence(rows, rs):
    if len(rs) < 20:
        return None
    # Wilder series starts at close index 14.
    offset = len(rows)-len(rs)
    for high, k, label in ((True,2,"bearish"),(False,3,"bullish")):
        pp = [i for i in pivots(rows,k,high) if i >= offset]
        if len(pp) >= 2:
            a,b=pp[-2:]
            if b < len(rows)-12:
                continue
            if (high and rows[b][k]>rows[a][k] and rs[b-offset]<rs[a-offset]
                    or not high and rows[b][k]<rows[a][k] and rs[b-offset]>rs[a-offset]):
                return label
    return "none"


def indicators(data):
    count = data["consecutive_latest_bars"]
    rows = data["bars"][-count:] if count and data["status"]=="fresh" else []
    c = [r[4] for r in rows]
    out = {"count":len(rows), "last_close_epoch":data["last_close_epoch"],
           "source":data["source"], "status":data["status"]}
    if not rows:
        return out
    es = {str(n):ema(c,n) for n in (9,21,50,200)}
    rs = {str(n):wilder_rsi_series(c,n) for n in (7,9,14)}
    mac = [ema(c[:i],12)-ema(c[:i],26) for i in range(26,len(c)+1)]
    sig=ema(mac,9)
    band = None
    if len(c)>=20:
        mid=statistics.mean(c[-20:]); sd=statistics.pstdev(c[-20:])
        band=[mid-2*sd,mid,mid+2*sd]
    v=sum(r[5] for r in rows[-20:])
    vwap=sum(r[6] for r in rows[-20:])/v if len(rows)>=20 and v>0 else None
    avg=statistics.mean(r[5] for r in rows[-21:-1]) if len(rows)>=21 else 0
    hi=max(r[2] for r in rows[-12:]); lo=min(r[3] for r in rows[-12:])
    out.update(close=c[-1],ema=es,rsi={k:v[-1] if v else None for k,v in rs.items()},
        macd=None if sig is None else {"line":mac[-1],"signal":sig,"hist":mac[-1]-sig},
        bb=band,vwap20=vwap,atr14=atr(rows),volume_multiple=rows[-1][5]/avg if avg>0 else None,
        divergence=divergence(rows,rs["14"]),swing_high=hi,swing_low=lo,
        fib_from_low={str(f):lo+(hi-lo)*f for f in (.236,.382,.5,.618,.786)},
        ema_direction=(1 if es["9"]>es["21"] else -1 if es["9"]<es["21"] else 0)
            if es["9"] is not None and es["21"] is not None else None)
    return out


def net(d,e,x,stop=False):
    x=x*(1-d*SLIP) if stop else x
    return d*(x-e)-FEE*(e+x)-FUNDING*e


def plan(name,d,level,quote,one,five,active,noise):
    p={"type":name,"direction":d,"watch":round(level,1),"triggered":bool(active),
       "entry":None,"stop":None,"target1":None,"target2":None,"net_rr":None,
       "formal_entry":False,"status":"watch_only"}
    if not noise or not math.isfinite(noise) or noise<=0:
        return dict(p,status="atr_missing")
    # Hypothetical price at the observed level, not a fill or an authorization.
    e=quote if active else level
    swing=min(b[3] for b in one[-5:]) if d==1 else max(b[2] for b in one[-5:])
    s=min(swing-e*.0002,e-noise) if d==1 else max(swing+e*.0002,e+noise)
    # Prefer confirmed pivots and latest completed extrema; never derive a
    # target solely from the desired R:R.
    k=2 if d==1 else 3
    levels=[five[i][k] for i in pivots(five,k,d==1)]
    levels.extend(b[k] for b in five[-6:])
    levels=sorted(set(x for x in levels if d*(x-e)>0),reverse=d==-1)
    p.update(entry=round(e,1),stop=round(s,1),invalidation=round(s,1))
    if not levels:
        return dict(p,status="target_room_unknown")
    # Never leap over the nearest obstacle to manufacture acceptable R:R.
    # Apply the buffer before testing direction; expose rejected barriers only
    # as diagnostics, not as an actionable target.
    p["nearest_barrier"]=round(levels[0],1)
    t=levels[0]-d*e*.00015
    e_tick=round(e,1)
    s_tick=(math.floor(s*10)/10 if d==1 else math.ceil(s*10)/10)
    t_tick=(math.floor(t*10)/10 if d==1 else math.ceil(t*10)/10)
    p.update(entry=e_tick,stop=s_tick,invalidation=s_tick)
    if d*(t_tick-e_tick)<=0:
        return dict(p,status="barrier_too_close")
    loss=-net(d,e_tick,s_tick,True)
    rr=net(d,e_tick,t_tick)/loss if loss>0 else None
    p.update(net_rr=round(rr,2) if rr is not None else None)
    if rr is None or rr<MIN_NET_RR or abs(s_tick-e_tick)/e_tick>.006:
        return dict(p,status="insufficient_room_or_risk",diagnostic_target=round(t_tick,1))
    p["target1"]=t_tick
    if len(levels)>1:
        t2=levels[1]-d*e*.00015
        t2=(math.floor(t2*10)/10 if d==1 else math.ceil(t2*10)/10)
        if d*(t2-t_tick)>0: p["target2"]=t2
    p.update(protection_watch=round(e_tick+d*max(e_tick*.002,abs(e_tick-s_tick)),1))
    return dict(p,status="candidate_observation" if active else "watch_only")



def analyse(snap,quote,market,book,at,previous_trend=None):
    derive_three_minute(snap)
    result={"policy":POLICY,"at":int(at),"quote":quote,"formal_entry":False,
            "orders":False,"frames":{k:indicators(v) for k,v in snap["intervals"].items()},
            "missing":["signed_trade_flow","settled_funding"],"plans":[],"priority":[]}
    result["funding_forecast"]=market.get("fundingRate")
    result["open_interest"]=None
    # The documented public response has no verified OI field/unit.
    result["missing"].append("open_interest")
    result["depth"]=book
    if book is None: result["missing"].append("depth")
    if result["funding_forecast"] is None: result["missing"].append("current_funding")
    frames=result["frames"]
    for k,f in frames.items():
        if f.get("ema",{}).get("200") is None: result["missing"].append(k+"_EMA200")
    one_data,five_data=snap["intervals"]["1m"],snap["intervals"]["5m"]
    a,b=frames["1m"],frames["5m"]
    if a["count"]<35 or b["count"]<35:
        return dict(result,ready=False,reason="fresh_history_insufficient")
    one=one_data["bars"][-a["count"]:]; five=five_data["bars"][-b["count"]:]
    # Distinct, observable A/B/C/D price conditions from completed candles.
    prior=one[-4:-1]; last=one[-1]; low=min(r[3] for r in prior); high=max(r[2] for r in prior)
    fh=max(r[2] for r in five[-3:]); fl=min(r[3] for r in five[-3:])
    fade=last[4]<last[1] and one[-2][4]>one[-4][4] and quote<last[1]
    down=last[4]<low and quote<low
    up=last[4]>high and quote>high
    d5=b["ema_direction"]; d15=frames.get("15m",{}).get("ema_direction")
    noise=max(quote*.0005,2*a["atr14"],b["atr14"])
    result["priority"]=["B","A","D","C"] if d5==-1 else ["C","D","A","B"] if d5==1 else ["D","C","A","B"]
    if up and d5==-1: result["priority"]=["C","B","A","D"]
    if down and d5==1: result["priority"]=["B","C","A","D"]
    # Range observations are not eligible without a balanced range and a reaction.
    ranged=fh-fl>=2*noise and d5!=d15
    near_low=quote<=fl+noise*.25; near_high=quote>=fh-noise*.25
    rd=1 if abs(quote-fl)<abs(quote-fh) else -1
    rtrigger=ranged and (near_low and rd==1 and up or near_high and rd==-1 and down)
    plans=[plan("A",-1,max(high,b["ema"]["9"]),quote,one,five,fade,noise),
           plan("B",-1,low,quote,one,five,down,noise),
           plan("C",1,high,quote,one,five,up,noise),
           plan("D",rd,fl if rd==1 else fh,quote,one,five,rtrigger,noise)]
    # Cross-check rather than requiring every lagging indicator to agree.
    # These scores are explanatory, not calibrated probabilities.
    scores={}
    for name,f in frames.items():
        if not f.get("count"): continue
        close=f["close"]; e=f["ema"]; rs=f["rsi"]; mac=f["macd"]
        votes={}
        if f["ema_direction"] is not None: votes["ema"]=f["ema_direction"]
        if rs["9"] is not None: votes["rsi9"]=1 if rs["9"]>55 else -1 if rs["9"]<45 else 0
        if mac is not None: votes["macd"]=1 if mac["hist"]>0 else -1 if mac["hist"]<0 else 0
        if f["vwap20"] is not None: votes["vwap20"]=1 if close>f["vwap20"] else -1 if close<f["vwap20"] else 0
        if f["bb"] is not None: votes["bb_mid"]=1 if close>f["bb"][1] else -1 if close<f["bb"][1] else 0
        if f["divergence"] in ("bullish","bearish"): votes["divergence"]=1 if f["divergence"]=="bullish" else -1
        scores[name]={"votes":votes,"score":sum(votes.values()) if votes else None}
    result["crosscheck"]=scores
    fast=sum((scores.get(k,{}).get("score") or 0)*w for k,w in (("1m",2),("5m",2),("15m",1)))
    if book is not None: fast+=1 if book["depth_imbalance5"]>.25 else -1 if book["depth_imbalance5"]<-.25 else 0
    if not up and not down and abs(fast)<=2 and ranged:
        result["priority"]=["D","C","A","B"] if fast>=0 else ["D","B","A","C"]
    elif fast<0 and not up: result["priority"]=["B","A","D","C"]
    elif fast>0 and not down: result["priority"]=["C","D","A","B"]
    if not ranged:
        plans[-1].update(status="range_not_confirmed",triggered=False,target1=None,target2=None,
                         net_rr=None)
        result["priority"]=[k for k in result["priority"] if k!="D"]+["D"]
    result["plans"]=sorted(plans,key=lambda p:result["priority"].index(p["type"]))
    result["qualified_priority"]=[p["type"] for p in result["plans"] if p["status"]=="candidate_observation"]
    result["coverage"]={k:{"bars":f["count"],"votes":len(scores.get(k,{}).get("votes",{})),
                            "ema200_ready":f.get("ema",{}).get("200") is not None}
                        for k,f in frames.items()}
    result["mixed_timeframes"]=d5 is not None and d15 is not None and d5!=d15
    # A/D can remain observation levels without a confirmed reversal or range.
    legacy_regime="bearish" if d5==-1 else "bullish" if d5==1 else "neutral"
    result.update(ready=True,reason="observation_only",legacy_regime=legacy_regime,
                  legacy_priority=list(result["priority"]),
                  legacy_qualified_priority=list(result["qualified_priority"]))
    trend=evaluate_trend(snap,previous_trend,quote=quote)
    result["trend"]=trend
    center=trend["center_direction"]
    timing=trend["timing_direction"] or trend.get("short_term_direction",0)
    result["regime"]="bullish" if center==1 else "bearish" if center==-1 else "neutral"
    result["priority_kind"]="center_observation" if center else "diagnostic_only"
    result["timing_priority"]=["C","D","A","B"] if timing==1 else ["B","A","D","C"] if timing==-1 else []
    result["priority"]=["C","D","A","B"] if center==1 else ["B","A","D","C"] if center==-1 else ["A","B","C","D"]
    result["plans"]=sorted(result["plans"],key=lambda p:result["priority"].index(p["type"]))
    # Old scalp plans remain diagnostic for comparison.
    result["qualified_priority"]=[]
    pick=conditional_plan(result,snap,trend,net)
    if trend.get("center_guard_reason") and trend.get("timing_direction"):
        # Keep evaluating suppressed timing opportunities as audit samples.
        # They must never become swing_plan or notification candidates.
        shadow_trend=dict(trend,preferred_direction=trend["timing_direction"],
                          phase=trend["timing_phase"])
        shadow=conditional_plan(result,snap,shadow_trend,net)
        result["center_shadow_plan"]=dict(shadow, status="center_shadow_only") if shadow else None
        audit=result.setdefault("setup_audit",{})
        audit["timing_reason"]=audit.get("reason")
        audit["reason"]=trend["center_guard_reason"]
        pick=None
    result["blocked_swing_plan"]=pick if pick and pick["status"]=="blocked_by_nearest_barrier" else None
    result["swing_plan"]=None if result["blocked_swing_plan"] else pick
    if not trend["macro_ready"]:
        result["missing"].append("full_higher_timeframe_trend")
    return result


def format_notice(r):
    at=datetime.fromtimestamp(r["at"],KST).strftime("%m-%d %H:%M:%S")
    qualified=r.get("qualified_priority",[])
    lines=["[LBank BTCUSDT | 1분 관찰 · 진입 미확정]",at+" KST",
           f'최근 체결가 {r["quote"]:,.1f}',
           ("관찰 우선순위: "+"/".join(r["priority"]) if r.get("priority_kind")!="diagnostic_only"
            else "중심 추세 미확정 · A/B/C/D 진단용 가격만 표시"),
           "현재 진입 검토 가능 후보: "+("/".join(qualified) if qualified else "없음 · 진입 보류")]
    trend=r.get("trend",{})
    if "center_direction" in trend:
        side={-1:"숏",0:"중립",1:"롱"}
        lines.append("중심 추세: "+side[trend["center_direction"]]+
                     " · 단기 관찰: "+side[trend["timing_direction"]])
    if r.get("mixed_timeframes"):
        lines.append("5분/15분 방향 충돌 · 반등과 추세 전환 구분 필요")
    if r.get("coverage"):
        lines.append("연속 봉: "+"/".join(f'{k} {v["bars"]}개' for k,v in r["coverage"].items()))
        if any(v["votes"]<3 for k,v in r["coverage"].items() if k in ("1h","4h")):
            lines.append("상위 시간봉 지표 부족 · 전체 추세 미확정")
    labels={"watch_only":"조건 미충족 · 관찰","candidate_observation":"조건 충족 후보 · 정식 진입 미확정",
            "insufficient_room_or_risk":"순손익비/위험 기준 미충족","barrier_too_close":"가까운 지지·저항으로 목표 설정 불가",
            "target_room_unknown":"목표 설정 근거 부족","atr_missing":"ATR 부족","range_not_confirmed":"박스권 미확인"}
    conditions={"A":"반등 저항 후 재하락","B":"하단 이탈 및 매도 재가속","C":"상단 돌파 및 유지","D":"박스권 확인 후 경계 반응"}
    for p in r["plans"]:
        lines.append(f'{p["type"]} {"롱" if p["direction"]==1 else "숏"} 관찰 {p["watch"]:,.1f} · {conditions[p["type"]]}')
        lines.append("  "+labels.get(p["status"],"조건 미확인"))
        if p["status"]=="candidate_observation" and p["target1"] is not None and p["net_rr"] is not None:
            lines.append(f'  가정 진입 {p["entry"]:,.1f} 손절 {p["stop"]:,.1f} 목표1 {p["target1"]:,.1f} 순R {p["net_rr"]:.2f}')
            if p["target2"] is not None: lines.append(f'  목표2 {p["target2"]:,.1f}')
            lines.append(f'  수익 보호 관찰 {p["protection_watch"]:,.1f}')
        elif p.get("nearest_barrier") is not None and p["status"]!="range_not_confirmed":
            lines.append(f'  인접 장애물 {p["nearest_barrier"]:,.1f} · 진입/손절/목표 미확정')
    lines.append("관찰 전용 · 자동주문 없음 · 미검증 비용/체결 · 정식 신호 잠금 유지")
    if r["missing"]: lines.append("미확인: "+", ".join(r["missing"]))

    return "\n".join(lines)


SWING_MIN_NET_RR = MIN_NET_RR


class CandidateEventGate:
    """Only a new, risk-qualified directional episode is a notification event.

    No periodic waiting, score or priority-only messages. No 5-minute throttle
    for a genuinely new opposite-direction candidate. Re-arm the same side
    only after three consecutive fresh minutes without qualified candidates.
    An observation gap is not evidence that an episode ended.
    """
    def __init__(self, min_net_rr=MIN_NET_RR):
        self.min_net_rr = min_net_rr
        self.active_direction = None
        self.clear_minutes = 0
        self.last_minute = None

    def evaluate(self, report):
        if not report.get("ready"):
            return []
        minute = int(report["at"]) // 60
        if self.last_minute is not None:
            if minute <= self.last_minute:
                return []
            if minute != self.last_minute + 1:
                self.clear_minutes = 0
        self.last_minute = minute
        valid = []
        for p in report.get("plans", []):
            if p.get("status") != "candidate_observation" or not p.get("triggered"):
                continue
            try:
                d=p["direction"]; e=p["entry"]; s=p["stop"]; t=p["target1"]; rr=p["net_rr"]
                if (d in (-1,1) and all(math.isfinite(v) and v>0 for v in (e,s,t))
                        and math.isfinite(rr) and rr>=self.min_net_rr
                        and d*(e-s)>0 and d*(t-e)>0):
                    valid.append(p)
            except (KeyError,TypeError,ValueError):
                continue
        sides={p["direction"] for p in valid}
        if not sides:
            self.clear_minutes += 1
            if self.clear_minutes >= 3:
                self.active_direction = None
            return []
        self.clear_minutes = 0
        if len(sides)!=1:
            return []  # conflicting qualified directions are not actionable
        direction=next(iter(sides))
        if direction==self.active_direction:
            return []
        self.active_direction=direction
        return valid


def format_event(report, candidates):
    """Publish only the event plans, not all rejected observation routes."""
    event=dict(report,plans=candidates,
               priority=[p["type"] for p in candidates],
               qualified_priority=[p["type"] for p in candidates])
    return format_notice(event).replace(
        "[LBank BTCUSDT | 1분 관찰 · 진입 미확정]",
        "[LBank BTCUSDT | 신규 유효 후보 · 진입 미확정]",1)


class TrendEventGate:
    """Independent informational momentum events; no entry/risk permission.

    Replay hypothesis: directional closed-minute displacement must exceed both
    absolute-percent and ATR thresholds, with current quote still confirming.
    Only a change of significant direction emits; ordinary waits never emit.
    """
    def __init__(self):
        self.history=[]
        self.direction=0

    def evaluate(self, report):
        f=report.get("frames",{}).get("1m",{})
        if f.get("status")!="fresh" or (not report.get("ready") and
                report.get("reason")!="fresh_history_insufficient"):
            self.history=[]
            return None
        try:
            t=int(f["last_close_epoch"]); close=float(f["close"])
            atr=float(f["atr14"]); quote=float(report["quote"])
            if not all(math.isfinite(x) and x>0 for x in (close,atr,quote)):
                return None
        except (KeyError,TypeError,ValueError,OverflowError):
            return None
        if self.history and t<=self.history[-1][0]:
            return None
        if self.history and t!=self.history[-1][0]+60:
            self.history=[]
        self.history.append((t,close))
        self.history=self.history[-11:]
        for n,pct,multiple,minimum in ((3,.003,1.5,2),(10,.0065,2.5,6)):
            if len(self.history)<=n:
                continue
            closes=[x[1] for x in self.history[-n-1:]]
            delta=closes[-1]-closes[0]
            d=1 if delta>0 else -1 if delta<0 else 0
            if not d:
                continue
            directional=sum(d*(b-a)>0 for a,b in zip(closes,closes[1:]))
            if (abs(delta)<max(closes[0]*pct,atr*multiple)
                    or directional<minimum or d*(quote-closes[0])<abs(delta)*.7):
                continue
            if d==self.direction:
                return None
            self.direction=d
            return {"direction":d,"minutes":n,"from":closes[0],"close":close,
                    "delta":delta,"pct":100*delta/closes[0],"atr":atr}
        return None


def format_trend_event(report,event):
    at=datetime.fromtimestamp(report["at"],KST).strftime("%m-%d %H:%M:%S")
    d=event["direction"]
    trend=report.get("regime")
    kind=("급반등" if trend=="bearish" else "상승 가속") if d==1 else ("급락 전환" if trend=="bullish" else "하락 가속")
    note=follow.hint(report,d) if "frames" in report and "15m" in report["frames"] else "진입 신호 아님"
    lines=[f"[BTC {follow.label(d)} | {note}]",at+" KST",
           f'{kind} 포착 | 최근 체결가 {report["quote"]:,.1f}',
           f'{event["minutes"]}분 완료봉 변화 {event["delta"]:+,.1f} USDT ({event["pct"]:+.2f}%)']
    p=next((p for p in report.get("plans",[]) if p["type"]==("C" if d==1 else "B")),None)
    if p:
        lines.append(f'{p["type"]}형 참고 관찰선 {p["watch"]:,.1f} (진입가 아님)')
    lines.append("조건 충족 시 별도 알림 · 자동주문 없음")
    return "\n".join(lines)



def swing_candidates(report, snap, max_stop_fraction=.006):
    """Reprice a completed 1m trigger at public depth for a 1-2h structural target."""
    if not report.get("ready") or not report.get("depth"):
        return []
    frames = report["frames"]
    five, fifteen = frames["5m"], frames["15m"]
    if five.get("count", 0) < 24 or fifteen.get("count", 0) < 8:
        return []
    one = snap["intervals"]["1m"]["bars"][-5:]
    hour_pair = snap["intervals"]["5m"]["bars"][-24:]
    last = one[-1]
    picks = []
    for p in report["plans"]:
        if p["type"] == "D" or not p["triggered"] or p.get("stop") is None:
            continue
        d = p["direction"]
        entry = report["depth"].get("ask" if d == 1 else "bid")
        if not entry or not math.isfinite(entry) or entry <= 0:
            continue
        if p["type"] == "A":
            if max(row[2] for row in one[-2:]) < p["watch"] or last[4] >= p["watch"] or entry >= p["watch"]:
                continue
        elif d*(entry-p["watch"]) <= 0:
            continue
        # Require the higher-frame break when either timeframe disagrees.
        aligned = all(d*(report["crosscheck"].get(tf, {}).get("score") or 0) > 0 for tf in ("5m", "15m"))
        index = 2 if d == 1 else 3
        extreme = max if d == 1 else min
        if not aligned:
            level = extreme(row[index] for row in hour_pair[-4:-1])
            if min(d*(last[4]-level), d*(entry-level), d*(five["close"]-level)) <= 0:
                continue
        stop = p["stop"]
        risk = d*(entry-stop)
        if risk <= 0:
            continue
        # Re-anchor the ATR floor at the executable quote; retain the original
        # structural invalidation and use the adjusted loss in target pricing.
        minimum = max(2*frames["1m"]["atr14"], five["atr14"], entry*.0005)
        if risk + .11 < minimum:
            stop = (math.floor if d==1 else math.ceil)((entry-d*minimum)*10)/10
        if d*(entry-stop) > entry*max_stop_fraction:
            continue
        # First confirmed 5m pivot from the preceding two hours, or their extreme.
        levels = [hour_pair[i][index] for i in pivots(hour_pair, index, d == 1)]
        levels.append(extreme(row[index] for row in hour_pair))
        ahead = sorted({v for v in levels if d*(v-entry) > 0}, reverse=d == -1)
        if not ahead:
            continue
        target = (math.floor if d == 1 else math.ceil)((ahead[0]-d*entry*.00015)*10)/10
        loss = -net(d, entry, stop, True)
        if loss <= 0:
            continue
        rr = net(d, entry, target)/loss
        if not math.isfinite(rr) or rr < SWING_MIN_NET_RR:
            continue
        picks.append(dict(p, entry=entry, stop=stop, invalidation=stop, target1=target, target2=None, net_rr=rr,
                          status="candidate_observation"))
    return picks


def delayed_status(p, e):
    d, s, t = p["direction"], p["stop"], p["target1"]
    if not e or not math.isfinite(e):
        return "unknown_quote"
    if min(d*(e-s), d*(t-e), d*(e-p["watch"])) <= 0:
        return "expired_structure"
    loss = -net(d,e,s,True)
    if loss <= 0 or net(d,e,t)/loss < SWING_MIN_NET_RR or abs(e-s)/e > .006:
        return "expired_risk"
    return "valid"


def response_room(p, bars):
    bars = bars[-35:]
    if len(bars)<35 or any(b[0]-a[0]!=60 for a,b in zip(bars,bars[1:])):
        return False
    # Replay observed signed minute paths around today's executable entry.
    # Each path must preserve the original stop, target, trigger and net RR.
    closes = [bar[4] for bar in bars]
    paths = len(closes)-10
    survived = sum(all(delayed_status(p,p["entry"]+closes[i+h]-closes[i])=="valid"
                       for h in range(1,11)) for i in range(paths))
    return survived*2 > paths


def audit_windows(path, report, bar, candidates):
    minute = int(report["at"])//60
    with closing(sqlite3.connect(path,timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS windows(start INTEGER,kind TEXT,pick TEXT,last INTEGER,state TEXT,PRIMARY KEY(start,kind))")
        for start,kind,raw,last,state in db.execute("SELECT * FROM windows").fetchall():
            age = minute-start
            if minute<=last:
                continue
            p = json.loads(raw)
            d = p["direction"]
            for h in (3,5,10):
                if last < start+h < minute:
                    LOG.info("SWING_DELAY_CHECK start=%s kind=%s minutes=%s result=missing_sample",start,kind,h)
            if minute-last>1 and state=="open":
                state="unknown_gap"
            stop_touch = bar[3]<=p["stop"] if d==1 else bar[2]>=p["stop"]
            target_touch = bar[2]>=p["target1"] if d==1 else bar[3]<=p["target1"]
            if state=="open" and (stop_touch or target_touch):
                state="unknown_first_bar" if age==1 and p["at"]%60 else "expired_level_touched"
            book=report.get("depth") or {}
            entry=book.get("ask" if d==1 else "bid")
            check=delayed_status(p,entry)
            if state=="open" and check.startswith("expired"):
                state=check
            if state=="open" and check=="unknown_quote":
                state="unknown_gap"
            if age in (3,5,10):
                LOG.info("SWING_DELAY_CHECK start=%s kind=%s minutes=%s result=%s entry=%s",start,kind,age,check if state=="open" else state,entry)
            if age>=10:
                db.execute("DELETE FROM windows WHERE start=? AND kind=?",(start,kind))
            else:
                db.execute("UPDATE windows SET last=?,state=? WHERE start=? AND kind=?",(minute,state,start,kind))
        for p in candidates:
            db.execute("INSERT OR IGNORE INTO windows VALUES(?,?,?,?,?)",
                       (minute,p["type"],json.dumps(dict(p,at=report["at"])),minute,"open"))


def swing_notice(report, pick):
    stamp = datetime.fromtimestamp(report["at"], KST).strftime("%m-%d %H:%M KST")
    side = "롱" if pick["direction"] == 1 else "숏"
    return (f"[ZB BTCUSDT | 스윙 관찰 후보] {stamp}\n"
            f"{pick['type']}형 {side} · 관찰선 {pick['watch']:,.1f}\n"
            f"호가 기준 진입 {pick['entry']:,.1f} · 구조 손절 {pick['stop']:,.1f}\n"
            f"목표 {pick['target1']:,.1f} · 비용 차감 손익비 {pick['net_rr']:.2f}\n"
            "3·5·10분 가격 변동폭 점검 · 체결 및 수익 미보장 · 정식 진입 미확정")

def repair_swing_frames(snap, audit_path, now, native_path=None):
    """Use archived validated BTCUSDT 5m replies only for missing intervals."""
    frames = snap["intervals"]
    base = {row[0]: row for row in frames["5m"]["bars"]}
    end = int(now) // 300 * 300
    first = end - 250 * (14400 if native_path else 300)
    if native_path:
        with closing(sqlite3.connect(Path(native_path).resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as native:
            for row in native.execute("SELECT start,open,high,low,close,volume,turnover FROM native_bars WHERE period=300 AND quality='stream_closed' AND start>=? AND start<? ORDER BY start",(first,end)):
                base[row[0]]=list(row)
    records=[]
    if audit_path.is_file():
        with closing(sqlite3.connect(audit_path.resolve().as_uri() + "?mode=ro", uri=True)) as audit:
            records = audit.execute("""SELECT start,payload FROM candle_checks
                WHERE status IN ('matched','native_derived_missing') AND start>=? AND start<?""",
                (first, end)).fetchall()
    recovered = []
    from lbank_zb.candle_evidence import REFERENCE_ROUTES, EVIDENCE_GRACE
    routes = {url for url, _ in REFERENCE_ROUTES}
    for start, payload in records:
        if start in base or start % 300:
            continue
        try:
            ref = json.loads(payload)["reference"]
            closed = start + 300
            if (ref["start"] != start or ref["source"] not in routes or not ref["ticket"]
                    or ref["source"] not in ref["corroborated_routes"]
                    or not closed <= ref["updated"] <= ref["server_ms"] / 1000 <= closed + EVIDENCE_GRACE
                    or not 0 <= ref["received_ms"] - ref["server_ms"] <= EVIDENCE_GRACE * 1000):
                continue
            values = [float(ref[k]) for k in ("open","high","low","close","volume","turnover")]
            o,h,l,c,v,t = values
            if not all(map(math.isfinite, values)) or not (0 < l <= min(o,c) <= max(o,c) <= h and min(v,t) >= 0):
                continue
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
        base[start] = [start, *values]
        recovered.append(start)
    if recovered or (native_path and base):
        with closing(sqlite3.connect(":memory:")) as merged:
            merged.execute("CREATE TABLE native_bars(start,open,high,low,close,volume,turnover,period,quality)")
            merged.executemany("INSERT INTO native_bars VALUES(?,?,?,?,?,?,?,300,'stream_closed')", base.values())
            filled = 0
            for name in (("5m","15m","1h","4h") if native_path else ("5m","15m")):
                previous = frames[name]
                if name == "1h" and native_path:
                    # Fill only historical holes for 1h/4h. Keep audited 5m/15m unchanged.
                    try:
                        uri = Path(native_path).resolve().as_uri() + "?mode=ro"
                        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as source:
                            extra = list(missing_blocks(source, base, first, end))
                        if extra:
                            merged.executemany("INSERT INTO native_bars VALUES(?,?,?,?,?,?,?,300,'stream_closed')", extra)
                            filled = len(extra)
                            LOG.info("V6_HIGHER_RECOVERY native_minute_blocks=%s", filled)
                    except sqlite3.Error:
                        LOG.exception("V6_HIGHER_RECOVERY_UNAVAILABLE")
                rebuilt = read_bars(merged, PERIODS[name], now)
                # Preserve older 15m history outside the 5m snapshot window.
                rows = {r[0]:r for r in previous["bars"]}
                rows.update({r[0]:r for r in rebuilt["bars"]})
                bars = [rows[k] for k in sorted(rows)][-250:]
                count = 0
                for row in reversed(bars):
                    if row[0] != rebuilt["expected_close_epoch"] - (count+1)*PERIODS[name]:
                        break
                    count += 1
                previous.update(bars=bars, consecutive_latest_bars=count, bar_count=len(bars),
                                missing_in_requested_window=250-len(bars), source="lbank_native_and_audited_5m" if not filled else "lbank_native_minutes_and_audited_5m")
                if count:
                    previous.update(status="fresh", last_close_epoch=rebuilt["expected_close_epoch"],
                                    age_seconds=int(now)-rebuilt["expected_close_epoch"])
    return len(recovered)


def candle_health(path, healthy, now, sender):
    """Persist debounced candle availability and ordered delivery across restarts."""
    with closing(sqlite3.connect(path, timeout=3)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS health(id INTEGER PRIMARY KEY, down INTEGER, since INTEGER)")
        db.execute("CREATE TABLE IF NOT EXISTS notices(id INTEGER PRIMARY KEY, down INTEGER, stamp INTEGER)")
        db.execute("INSERT OR IGNORE INTO health VALUES(1,0,NULL)")
        down, since = db.execute("SELECT down,since FROM health WHERE id=1").fetchone()
        since = None if healthy else (int(now) if since is None else since)
        state = 0 if healthy else int(down or now-since >= 90)
        if state != down:
            db.execute("INSERT INTO notices(down,stamp) VALUES(?,?)", (state,int(now)))
        db.execute("UPDATE health SET down=?,since=? WHERE id=1", (state,since))
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        event = db.execute("SELECT id,down,stamp FROM notices ORDER BY id LIMIT 1").fetchone()
        if event:
            key, stopped, stamp = event
            label = "스윙 감시 중단 · 연속 완료봉 부족" if stopped else "스윙 봉 감시 복구 · 연속 완료봉 확보"
            if sender("[ZB BTCUSDT] " + label + " | " + datetime.fromtimestamp(stamp,KST).strftime("%H:%M KST")):
                db.execute("DELETE FROM notices WHERE id=?", (key,))
                LOG.info("SWING_CANDLE_NOTICE down=%s acknowledged=true",stopped)


class PullbackTracker:
    """One completed-minute decision per fresh pullback in a higher-frame trend."""
    def __init__(self):
        self.previous = None
        self.leg = None

    def observe(self, report):
        frames = report["frames"]
        one, five, fifteen = (frames[t] for t in ("1m", "5m", "15m"))
        stamp = one.get("last_close_epoch")
        if not report.get("ready") or not report.get("depth") or fifteen.get("count", 0) < 8:
            self.previous = self.leg = None
            return "history_or_depth", None
        close, mean = one["close"], one["ema"]["9"]
        previous = self.previous
        self.previous = (stamp, close, mean)
        if not previous or stamp != previous[0] + 60:
            self.leg = None
            return "new_sequence", None
        scores = [report["crosscheck"][t].get("score") or 0 for t in ("5m", "15m")]
        direction = 1 if min(scores) >= 1 else -1 if max(scores) <= -1 else 0
        if not direction or (self.leg and self.leg[0] != direction):
            self.leg = None
        if not direction:
            return "mixed_trend", None
        d = direction
        if d * (close - mean) <= 0:
            if self.leg:
                _, start, extreme = self.leg
                self.leg = (d, start, min(close, extreme) if d == 1 else max(close, extreme))
            elif d * (previous[1] - previous[2]) > 0:
                self.leg = (d, stamp, close)
            return "pullback", None
        if not self.leg:
            return "waiting", None
        _, start, extreme = self.leg
        self.leg = None
        if stamp - start > 10*60 or d*(close-previous[1]) <= 0:
            return "late_reclaim", None
        entry = report["depth"]["ask" if d == 1 else "bid"]
        risk = max(d*(entry-extreme)+entry*.0002, one["atr14"], entry*.0005)
        stop = (math.floor if d == 1 else math.ceil)((entry-d*risk)*10)/10
        if abs(entry-stop) > entry*.006:
            return "stop_width", None
        key = "swing_high" if d == 1 else "swing_low"
        levels = [frame.get(key) for frame in (five, fifteen)]
        ahead = [level for level in levels if level and d*(level-entry)>0]
        if not ahead:
            return "no_target", None
        target = (math.floor if d == 1 else math.ceil)(((min if d == 1 else max)(ahead)-d*entry*.00015)*10)/10
        rr = net(d,entry,target)/-net(d,entry,stop,True)
        if rr < SWING_MIN_NET_RR:
            return "net_rr", None
        return "qualified", dict(direction=d,entry=entry,stop=stop,target=target,net_rr=rr)


class PullbackStudy:
    """Replay independently of alert delivery. Ambiguous bars stay unresolved."""
    def __init__(self):
        self.tracker = PullbackTracker()
        self.open_case = None
        self.last_stamp = None

    def evaluate(self, report, snap):
        one = snap["intervals"]["1m"]["bars"][-1]
        stamp = one[0] + 60
        if self.open_case:
            started, p = self.open_case
            d = p["direction"]
            stopped = one[3] <= p["stop"] if d == 1 else one[2] >= p["stop"]
            reached = one[2] >= p["target"] if d == 1 else one[3] <= p["target"]
            outcome = None
            if stamp != self.last_stamp + 60:
                outcome = "missing_interval"
            elif stopped and reached:
                outcome = "intrabar_order_unknown"
            elif stopped or reached:
                outcome = "stop_touch" if stopped else "target_touch"
            elif stamp-started >= 7200:
                outcome = "time_exit"
            if outcome:
                LOG.info("SWING_PULLBACK_RESULT start=%s end=%s result=%s close=%s", started, stamp, outcome, one[4])
                self.open_case = None
        self.last_stamp = stamp
        reason, pick = self.tracker.observe(report)
        if pick and self.open_case is None:
            self.open_case = (stamp,pick)
            LOG.info("SWING_PULLBACK_CASE start=%s setup=%s",stamp,json.dumps(pick,allow_nan=False))
        LOG.info("SWING_PULLBACK_FILTER minute=%s result=%s",stamp,reason)


def recovery_watch(report, rows, path, sender):
    """Watch the registered support across fresh pullbacks on closed bars."""
    one = report["frames"]["1m"]
    minute = one["last_close_epoch"]
    if not rows or rows[-1][0]+60 != minute or report["at"]-minute > 30:
        return
    bar = rows[-1]
    if one.get("status") != "fresh" or not one.get("atr14"):
        return
    with closing(sqlite3.connect(path, timeout=3)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS recovery_watch
            (id TEXT PRIMARY KEY, state TEXT, stamp INTEGER, low REAL, high REAL, extreme REAL)""")
        row = db.execute("SELECT state,stamp,low,high,extreme FROM recovery_watch WHERE id='btc'").fetchone()
        if not row:
            row = ("registered",0,47285.,47420.,47285.)
        state, last, low, high, extreme = row
        if minute <= last:
            return
        reason = state
        # A completed cycle rearms only on a new pullback from above the zone.
        if state == "done" and len(rows)>=2 and rows[-2][3]>high and bar[3]<=high:
            state = "registered"
        if state == "armed" and last != minute-60:
            state = "registered"
        if state == "registered" and bar[3]<=high and bar[2]>=low and bar[4]>=low:
            extreme = bar[3]
            state = "armed"
        if bar[4]<low:
            state, reason = "done","support_broken"
        elif state == "armed":
            extreme = min(extreme,bar[3])
            reason = "touched"
            if bar[4]>high and bar[4]>bar[1]:
                state, reason = "done","no_fresh_ask"
                depth = report.get("depth") or {}
                entry = depth.get("ask")
                if entry and entry>=high:
                    stop = math.floor(min(extreme-entry*.0002,entry-one["atr14"])*10)/10
                    targets = (47700.,47880.,48060.)
                    rr = statistics.mean(net(1,entry,t) for t in targets)/-net(1,entry,stop,True)
                    reason = "reward_or_structure"
                    first_rr=net(1,entry,targets[0])/-net(1,entry,stop,True)
                    guarded=report.get("trend",{}).get("preferred_direction")==1
                    if guarded and entry<targets[0] and stop<entry and rr>=SWING_MIN_NET_RR and first_rr>=SWING_MIN_NET_RR:
                        notice = (f"[LBank BTCUSDT | 지지 회복 롱 후보] {datetime.fromtimestamp(minute,KST):%m-%d %H:%M KST}\n"
                                  f"관찰 {low:,.0f}~{high:,.0f} · 매도호가 {entry:,.1f} · 손절관찰 {stop:,.1f}\n"
                                  f"목표 47,700 / 47,880 / 48,060 · 균등분할 순손익비 {rr:.2f} · 자동주문 없음")
                        reason = "acknowledged" if sender(notice) else "delivery_failed"
                        if reason=="delivery_failed":
                            state="armed"
        db.execute("INSERT OR REPLACE INTO recovery_watch VALUES('btc',?,?,?,?,?)",
                   (state,minute,low,high,extreme))
        LOG.info("BTC_RECOVERY_WATCH minute=%s zone=%s~%s state=%s reason=%s",minute,low,high,state,reason)


def candidate_withdrawal(report, candidate):
    """Only a previously delivered candidate can generate a withdrawal."""
    if not candidate:
        return None
    d = candidate["direction"]
    trend = report.get("trend", {})
    if not trend.get("ready"):
        return "trend_data_unavailable"
    if d*(report["quote"]-candidate["stop"]) <= 0:
        return "candidate_stop_breached"
    if trend.get("preferred_direction") != d or trend.get("episode") != candidate["episode"]:
        return trend.get("guard_reason") or "trend_direction_changed"
    if report.get("blocked_swing_plan"):
        return "nearest_barrier_rr_insufficient"
    return None


class Observer:
    def __init__(self,path=None,client=None,sender=None):
        self.path=path or os.getenv("LBANK_NATIVE_CANDLE_DB","/data/lbank_native_candles.sqlite3")
        self.client=client or PublicClient()
        self.sender=sender or TelegramTransport().send
        self.last_minute=None
        self.swings=CandidateEventGate(SWING_MIN_NET_RR)
        self.events=CandidateEventGate()
        self.trends=TrendEventGate()
        self.pullback_study=PullbackStudy()
        self.trend_state=None
        self.trend_episode_sent=None
        self.trend_retry_after=0
        self.active_notice=None
        self.withdraw_retry_after=0
        self.last_momentum_notice=0
        self.last_move={}
        self.motion_enabled=os.getenv("LBANK_MOVE_ALERTS")=="true"
        LOG.info("MOVE_CONFIG enabled=%s min_rr=%s push=%s",self.motion_enabled,MIN_NET_RR,bool(os.getenv("PUSHOVER_USER_KEY") and os.getenv("PUSHOVER_APP_TOKEN")))
        self.higher_cache={}
        self.higher_cache_stamp=None
        self.trend_state_path=self.path+".trend_v5_state.json"
        try:
            with open(self.trend_state_path,encoding="utf-8") as f:
                saved=json.load(f)
            self.last_move=saved.get("last_move") or {}
            candidate=saved.get("trend")
            if isinstance(candidate,dict) and isinstance(candidate.get("stamp"),int) and 0<=time.time()-candidate["stamp"]<86400:
                self.trend_state=candidate
                self.trend_episode_sent=saved.get("sent")
                self.active_notice=saved.get("active_notice")
                self.last_momentum_notice=saved.get("last_momentum_notice",0)
        except (OSError,ValueError,TypeError,AttributeError):
            pass

    def save_trend_state(self):
        try:
            tmp=self.trend_state_path+".tmp"
            with open(tmp,"w",encoding="utf-8") as f:
                json.dump({"last_move":self.last_move,"trend":self.trend_state,"sent":self.trend_episode_sent,
                           "active_notice":self.active_notice,"last_momentum_notice":self.last_momentum_notice},f,allow_nan=False)
            os.replace(tmp,self.trend_state_path)
        except (OSError,ValueError,TypeError):
            LOG.warning("TREND_STATE_PERSIST_FAILED")

    def poll(self,now):
        if int(now)//60*60==self.last_minute: return False
        notify = os.getenv("LBANK_MINUTE_OBSERVER_NOTIFY","true").lower()=="true"
        health_path = self.path + ".swing_health.sqlite3"
        try:
            snap=snapshot(self.path,list(PERIODS),now=now)
        except (OSError, sqlite3.Error):
            if notify:
                candle_health(health_path, False, now, self.sender)
            raise
        audit = Path(os.getenv("LBANK_ZB_ENGINE_DB","/data/lbank_zb_engine.sqlite3")).with_name("lbank_zb_candle_evidence.sqlite3")
        try:
            bucket=int(now)//300*300
            extended=bucket!=self.higher_cache_stamp
            recovered = repair_swing_frames(snap,audit,now,self.path if extended else None)
            # Keep the best verified history for the SAME sealed candle only.
            # A newer expected close always requires fresh data.
            for k in ("15m","1h","4h"):
                current=snap["intervals"][k]
                cached=self.higher_cache.get(k)
                if (cached and cached.get("status")=="fresh"
                        and cached["expected_close_epoch"]==current["expected_close_epoch"]
                        and cached["consecutive_latest_bars"]>current["consecutive_latest_bars"]):
                    current=snap["intervals"][k]=cached.copy()
                if current.get("status")=="fresh":
                    self.higher_cache[k]=current.copy()
                else:
                    self.higher_cache.pop(k,None)
            if extended:
                self.higher_cache_stamp=bucket
        except sqlite3.Error as exc:
            recovered = 0
            LOG.warning("SWING_ARCHIVE_READ_FAILED type=%s",type(exc).__name__)
        counts = [snap["intervals"][tf]["consecutive_latest_bars"] for tf in ("1m","5m","15m")]
        if notify:
            candle_health(health_path, all(n>=limit for n,limit in zip(counts,(35,35,35))), now, self.sender)
        if recovered and now % 60 >= 15:
            LOG.info("SWING_ARCHIVE_RECOVERY verified_5m=%s consecutive=%s", recovered, counts)
        one=snap["intervals"]["1m"]
        if one["status"]!="fresh": return False
        minute=one["last_close_epoch"]
        if minute==self.last_minute: return False
        markets,rec=self.client.get("marketData",{"productGroup":"SwapU"})
        market=self.client.select(markets)
        q=float(market["lastPrice"]); at=int(time.time())
        if not math.isfinite(q) or q<=0 or not 0<=at-int(market["lastTime"])<=30 or str(market["instrumentStatus"])!="2":
            raise ValueError("stale_or_invalid_market")
        book=None
        try:
            depth,record=self.client.get("marketOrder",{"symbol":"BTCUSDT","depth":5})
            if depth.get("symbol")=="BTCUSDT" and 0<=time.time()-record["received"]<=8:
                book=extract_features(depth)
        except Exception as exc:
            LOG.warning("MINUTE_OBSERVER_DEPTH_UNAVAILABLE type=%s",type(exc).__name__)
        # Discard snapshots when a further minute closed during the network fetch.
        at=int(time.time())
        if at//60*60!=minute or at-int(market["lastTime"])>30:
            return False
        report=analyse(snap,q,market,book,at,self.trend_state)
        trend=report.get("trend",{})
        if trend.get("ready"):
            prior=self.trend_state or {}
            changed=any(trend.get(k)!=prior.get(k) for k in
                        ("state_version","structural_state","center_state","preferred_direction","phase","guard_reason"))
            self.trend_state=trend
            if changed:
                self.save_trend_state()
        self.last_minute=minute
        LOG.info("MINUTE_OBSERVER_REPORT %s",json.dumps(report,allow_nan=False,separators=(",",":")))
        if os.getenv("LBANK_HISTORY_V3")=="true" and report.get("frames"):
            try:
                report["history"]=history.assess(report,snap)
                LOG.info("BTC_HISTORY_ANALYSIS %s",json.dumps(report["history"],allow_nan=False,separators=(",",":")))
            except Exception:
                LOG.exception("BTC_HISTORY_ANALYSIS_ERROR")
        reason=candidate_withdrawal(report,self.active_notice)
        withdrawal_due=bool(reason and notify)
        if withdrawal_due and at>=self.withdraw_retry_after:
            self.withdraw_retry_after=at+60
            labels={"trend_data_unavailable":"추세 자료 부족",
                    "candidate_stop_breached":"후보 손절 관찰선 이탈",
                    "trend_direction_changed":"기존 방향 또는 후보 변경",
                    "sealed_minute_structure_breach":"완료 1분봉 구조 이탈",
                    "quote_structure_breach":"현재가 구조 이탈",
                    "opposing_closed_frames":"반대 시간봉 근거",
                    "countertrend_not_confirmed":"상위 추세와 불일치",
                    "center_countertrend":"중심 추세와 반대 방향",
                    "center_unconfirmed":"중심 추세 미확정",
                    "nearest_barrier_rr_insufficient":"첫 장애물 손익비 미달"}
            side="롱" if self.active_notice["direction"]==1 else "숏"
            msg=(f"[LBank BTCUSDT | 기존 {side} 후보 철회] {datetime.fromtimestamp(at,KST):%m-%d %H:%M:%S} KST\n"
                 f"{labels.get(reason,reason)} · 현재가 {q:,.1f}\n"
                 "기존 관찰 후보 사용 중지 · 반대 진입 신호 아님 · 자동주문 없음")
            try:
                ack=move.deliver(self.sender,msg)
                LOG.info("TREND_WITHDRAWAL_DELIVERY episode=%s reason=%s acknowledged=%s",self.active_notice["episode"],reason,ack)
                if ack:
                    self.active_notice=None
                    self.save_trend_state()
            except Exception as exc:
                LOG.warning("TREND_WITHDRAWAL_DELIVERY_FAILED type=%s",type(exc).__name__)
        moved=False
        if self.motion_enabled and notify and not withdrawal_due:
            try:
                moved=move.dispatch(self,report,MIN_NET_RR,datetime.fromtimestamp(at,KST).strftime("%H:%M"))
            except Exception as exc:
                LOG.warning("MOVE_ERROR type=%s",type(exc).__name__)
        if notify and self.motion_enabled and not moved and not withdrawal_due and not report.get("swing_plan"):
            try:
                moved=fast.watch(self,report,snap["intervals"]["1m"]["bars"])
            except Exception as exc:
                LOG.warning("EARLY300_ERROR type=%s",type(exc).__name__)
        ev=self.trends.evaluate(report)
        if ev:
            LOG.info("TREND_MOMENTUM_EVENT minute=%s direction=%s delta=%s",minute,ev["direction"],ev["delta"])
            if (notify and not moved and not withdrawal_due and
                    (at-self.last_momentum_notice>=300 or
                     (self.motion_enabled and ev["direction"]!=self.last_move.get("direction")))):

                try:
                    ack=move.deliver(self.sender,format_trend_event(report,ev))
                    LOG.info("TREND_MOMENTUM_DELIVERY minute=%s acknowledged=%s",minute,ack)
                    if ack:
                        self.last_move["direction"]=ev["direction"]
                        self.last_momentum_notice=at
                        self.save_trend_state()
                except Exception as exc:
                    LOG.warning("TREND_MOMENTUM_DELIVERY_FAILED type=%s",type(exc).__name__)
        if notify and self.motion_enabled:
            try:
                follow.update(self,report)
            except Exception as exc:
                LOG.warning("FOLLOW300_ERROR type=%s",type(exc).__name__)
        try:
            self.pullback_study.evaluate(report,snap)
        except (KeyError, ValueError, TypeError, IndexError, ArithmeticError):
            LOG.exception("SWING_PULLBACK_STUDY_ERROR")
            self.pullback_study=PullbackStudy()
        swings=swing_candidates(report,snap)
        rows = snap["intervals"]["1m"]["bars"]
        if notify:
            try:
                recovery_watch(report, rows, self.path+".recovery.sqlite3", self.sender)
            except (sqlite3.Error, ValueError, OSError) as exc:
                LOG.warning("BTC_RECOVERY_WATCH_ERROR type=%s", type(exc).__name__)
        try:
            track(self.path + ".setup_audit.sqlite3", report, rows[-1], net)
            LOG.info("V6_SETUP_AUDIT minute=%s reason=%s", minute,
                     (report.get("setup_audit") or {}).get("reason", "unavailable"))
        except (sqlite3.Error, ValueError, TypeError, KeyError, IndexError):
            LOG.exception("V6_SETUP_AUDIT_UNAVAILABLE")
        baseline = swings
        swings = [p for p in baseline if response_room(p,rows)]
        LOG.info("SWING_RESPONSE_ROOM minute=%s baseline=%s passed=%s",minute,len(baseline),len(swings))
        try:
            audit_windows(self.path+".swing_windows.sqlite3",report,rows[-1],baseline)
        except sqlite3.Error:
            LOG.exception("SWING_DELAY_AUDIT_UNAVAILABLE")
        # Comparison cohort: preserve live risk limits and log only additional setups.
        wider = swing_candidates(report, snap, max_stop_fraction=.02)
        additional = [p for p in wider if abs(p["entry"]-p["stop"])/p["entry"] > .006]
        LOG.info("SWING_WIDTH_STUDY minute=%s baseline=%s additional=%s plans=%s",
                 minute, len(swings), len(additional),
                 json.dumps(additional, allow_nan=False, separators=(",", ":")))
        # The old strategy remains in logs, not competing notifications.
        LOG.info("SWING_PICK_EVALUATED minute=%s qualified=%s event=False min_net_rr=%s delivery=legacy_log_only",minute,len(swings),SWING_MIN_NET_RR)
        pick=report.get("swing_plan")
        LOG.info("MULTIHORIZON_TREND minute=%s phase=%s preferred=%s macro=%s invalidation=%s candidate=%s center=%s timing=%s center_phase=%s",
                 minute,trend.get("phase"),trend.get("preferred_direction"),trend.get("macro_direction"),
                 trend.get("invalidation"),bool(pick),trend.get("center_direction"),
                 trend.get("timing_direction"),trend.get("center_phase"))
        if pick and notify and not withdrawal_due and pick["episode"] is not None and pick["episode"]!=self.trend_episode_sent and at>=self.trend_retry_after:
            self.trend_retry_after=at+300
            try:
                side="롱" if pick["direction"]==1 else "숏"
                targets=" / ".join(f'{t["price"]:,.1f} (순R {t["net_rr"]:.2f})' for t in pick["targets"])
                barriers=", ".join(f'{v:,.1f}' for v in pick["intermediate_barriers"]) or "별도 확인"
                macro="상위 시간봉 충분" if pick["macro_ready"] else "1·4시간봉 일부 미확보"
                phase="추세 전환 형성" if trend["phase"]=="reversal_forming" else "추세 지속"
                message=(f"[LBank BTCUSDT | 조건부 추세 스윙 후보] {datetime.fromtimestamp(at,KST):%m-%d %H:%M KST}\n"
                         f"{phase} · {side} · {macro}\n"
                         f"첫 장애물까지 순R {pick['nearest_net_rr']:.2f} · 확장 목표는 조건부\n"
                         f"호가 {pick['entry']:,.1f} · 구조 손절 후보 {pick['stop']:,.1f}\n"
                         f"추세 무효화 {pick['trend_invalidation']:,.1f}\n"
                         f"확장 목표 {targets}\n"
                         f"중간 저항/지지 {barriers}\n"
                         "중간 장애물 돌파 조건부 · 가격 변동 시 재평가 · 정식 진입 미확정 · 자동주문 없음")
                ack=move.deliver(self.sender,message+history.context(report.get("history")))
                LOG.info("MULTIHORIZON_SWING_DELIVERY minute=%s episode=%s acknowledged=%s",minute,pick["episode"],ack)
                if ack:
                    self.trend_episode_sent=pick["episode"]
                    self.active_notice={k:pick[k] for k in ("episode","direction","stop")}
                    self.save_trend_state()
            except Exception as exc:
                LOG.warning("MULTIHORIZON_SWING_DELIVERY_FAILED type=%s",type(exc).__name__)
        return True

    def run(self):
        LOG.info("MINUTE_OBSERVER_STARTED policy=%s formal_entry=false orders=false",POLICY)
        marker=self.path+".swing_alert_v1_ack"
        if os.getenv("LBANK_MINUTE_OBSERVER_NOTIFY","true").lower()=="true" and not os.path.exists(marker):
            try:
                ack=self.sender("[ZB | 스윙 알림 연결 점검] 1~2시간 후보의 자동 감시를 시작했습니다. 이 메시지는 매매 신호가 아닙니다.")
                LOG.info("SWING_PICK_TRANSPORT_CHECK acknowledged=%s",bool(ack))
                if ack:
                    with open(marker,"a",encoding="utf-8"):
                        pass
            except Exception as exc:
                LOG.warning("SWING_PICK_TRANSPORT_CHECK failed type=%s",type(exc).__name__)
        while True:
            try:
                self.poll(time.time())
            except Exception as exc:
                LOG.warning("MINUTE_OBSERVER_UNAVAILABLE type=%s existing_monitor_unchanged=true",type(exc).__name__)
            time.sleep(5)


def start_minute_observer():
    if os.getenv("LBANK_MINUTE_OBSERVER_ENABLED","true").lower()!="true":
        return
    LOG.info("EARLY300_ROUTE private_match=%s",fast.route())
    history.start()
    threading.Thread(target=Observer().run,name="lbank-minute-observer",daemon=True).start()
