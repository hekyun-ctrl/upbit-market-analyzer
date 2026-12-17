"""Contraction evidence only authorizes an unfilled conditional price trigger."""
from math import isfinite


def window(rows):
    # Each completed candle uses its own prior twenty, excluding itself.
    if len(rows)<26:return []
    result=[]
    for i in range(len(rows)-6,len(rows)):
        prior=rows[i-20:i]
        avg=sum(b[5] for b in prior)/20
        total=sum(b[5] for b in rows[i-19:i+1])
        if min(avg,total,rows[i][5])<=0:return []
        result.append([rows[i][4],rows[i][5]/avg,sum(b[6] for b in rows[i-19:i+1])/total])
    return result


def qualify(r,d,scores):
    one=r["frames"]["1m"]
    samples=one.get("volume_window") or []
    if len(samples)!=6 or any(len(row)!=3 or not all(isinstance(v,(int,float)) and
            isfinite(v) and v>0 for v in row) for row in samples):return None
    close,vol,vwap=zip(*samples)
    if close[-1]!=one["close"] or abs(vol[-1]-one["volume_multiple"])>1e-6:return None
    if not .20<=vol[-1]<1.25 or min(vol[-3:])<.1:return None
    if (scores["1h"]<0 or min(scores["5m"],scores["15m"])<3 or
            min(scores["1m"],scores["3m"])<1 or r["history"]["pressure_of_7"]<6):return None
    if any(d*(r["frames"][k].get("macd") or {}).get("hist",0)<=0 for k in ("3m","5m")):return None
    wt=one.get("wt") or {}
    if wt.get("cross")==-d or (one.get("macd") or {}).get("div")==-d:return None
    atr=one["atr14"]
    if d*(close[-1]-vwap[-1])<=0 or d*(close[-1]-close[-2])<=0:return None
    # A recent participation spike followed by a quieter VWAP recovery.
    if (max(vol[-4:-1])>=1.25 and vol[-1]<=.7*max(vol[-4:-1])
        and any(d*(c-v)<=0 for c,v in zip(close[-4:-1],vwap[-4:-1]))
        and abs(close[-1]-vwap[-1])<=atr):
        return "pullback"
    # Compression must have prior participation and an independently tested level.
    if (one.get("press_high" if d==1 else "press_low")
        and sum(vol[:3])>=3 and sum(vol[3:])<=.75*sum(vol[:3])
        and max(close[3:])-min(close[3:])<=atr):
        return "compression"
    return None
