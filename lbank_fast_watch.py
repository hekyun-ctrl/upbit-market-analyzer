"""Early movement notification only. No execution or trade approval."""
import logging
import lbank_follow as follow
import math
import os
from datetime import datetime, timezone, timedelta

LOG=logging.getLogger("btc_fast")
KST=timezone(timedelta(hours=9))

def route():
    target=os.getenv("BTC_PRIVATE_EXPECTED","")
    chat=os.getenv("TELEGRAM_CHAT_ID","")
    return "unknown" if not target.isdigit() or not chat else ("match" if target==chat else "different")

def detect(report, previous):
    try:
        f=report["frames"]["1m"]
        g=report["frames"]["15m"]
        if f["status"]!="fresh" or g["status"]!="fresh": return
        stamp=f["last_close_epoch"]
        if not 0<=report["at"]-stamp<35 or not 0<=stamp-g["last_close_epoch"]<900:return
        if previous[0]!=stamp-60:return
        q,c,atr=report["quote"],f["close"],f["atr14"]
        ema=f["ema"].get("21",f["ema"].get(21))
        v=f["vwap20"]
        rsi=f["rsi"].get("7",f["rsi"].get(7))
        hist=f["macd"]["hist"]
        if not all(math.isfinite(x) and x>0 for x in (q,c,atr,ema,v,rsi,previous[1])):return
        if not math.isfinite(hist) or abs(q-c)>atr*.75:return
        d=1 if c>previous[1] else -1
        level=max(v,ema) if d==1 else min(v,ema)
        if d*(previous[1]-level)>=0 or min(d*(c-level),d*(q-level))<=0:return
        if d*(c-previous[1])<max(atr, .0012*c) or d*hist<=0 or d*(rsi-50)<5:return
        target=g["swing_high" if d==1 else "swing_low"]
        if not math.isfinite(target) or target<=0 or d*(target-q)<follow.MIN_TARGET_DISTANCE:return
        return d,level,target
    except (KeyError,TypeError,ValueError,AttributeError,IndexError):
        return

def watch(observer,report,rows):
    if len(rows)<2:return False
    event=detect(report,(rows[-2][0]+60,rows[-2][4]))
    if not event:return False
    d,level,target=event
    now=report["at"];s=observer.last_move
    key="early300_"+str(d)
    if now-s.get(key,0)<1200 or now-s.get("early_any",0)<180:return False
    if s.get("direction")==d and now-observer.last_momentum_notice<300:return False
    q=report["quote"]
    side="상승" if d==1 else "하락"
    ref="고점" if d==1 else "저점"
    center=(report.get("trend") or {}).get("center_direction")
    bias={1:"상승",-1:"하락"}.get(center,"미확정")
    msg=(f"[BTC {side} 초기 감지 | {follow.hint(report,d)}] {datetime.fromtimestamp(now,KST):%H:%M:%S} KST\n"
         f"현재 {q:,.1f} · 1분 EMA21·VWAP 동시 통과 · 중기 {bias}\n"
         f"15분봉 구간 {ref} {target:,.1f}까지 {abs(target-q):,.0f}달러 · 기준선 {level:,.1f}\n"
         "과거 가격까지의 거리 · 조건 충족 시 별도 알림")
    s["early_any"]=now
    observer.save_trend_state()
    ack=observer.sender(msg)
    LOG.info("EARLY300 direction=%s quote=%.1f reference=%.1f telegram=%s route=%s",d,q,target,bool(ack),route())
    if ack:
        s[key]=now
        s["direction"]=d
        observer.last_momentum_notice=now
        observer.save_trend_state()
    return bool(ack)
