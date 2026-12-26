"""Closed-bar oscillators and an independent, conditional-only breakout path."""
from math import isfinite


def ema(xs,n):
    out=[]
    for x in xs:
        out.append(x if not out else out[-1]+2/(n+1)*(x-out[-1]))
    return out


def indicators(rows):
    if len(rows)<40:return {}
    typical=[sum(row[2:5])/3 for row in rows]
    closes=[row[4] for row in rows]
    if not all(isfinite(x) and x>0 for x in typical+closes):return {}
    residual=[p-a for p,a in zip(typical,ema(typical,10))]
    dev=ema([abs(x) for x in residual],10)
    ci=[x/(.015*y) for x,y in zip(residual,dev) if y>0]
    out={}
    if len(ci)>=25:
        wt=ema(ci,21)
        slow=sum(wt[-4:])/4
        prev=sum(wt[-5:-1])/4
        cross=1 if wt[-2]<=prev and wt[-1]>slow else -1 if wt[-2]>=prev and wt[-1]<slow else 0
        out["wt"]=dict(fast=wt[-1],slow=slow,cross=cross,delta=wt[-1]-wt[-2],
                       extreme=60 if -cross*wt[-2]>=60 else 53 if -cross*wt[-2]>=53 else 0)
    def seeded(v,n):
        return ema([sum(v[:n])/n]+v[n:],n)
    osc=[100*(a-b)/b for a,b in zip(seeded(closes,12)[14:],seeded(closes,26))]
    sig=seeded(osc,9)
    h=[x-y for x,y in zip(osc[8:],sig)]
    out["ppo"]=dict(line=osc[-1],signal=sig[-1],hist=h[-1],delta=h[-1]-h[-2])
    # Distinct tests, progressively smaller reactions at the same boundary.
    for d,key in ((1,"high"),(-1,"low")):
        highs=[d*r[2 if d==1 else 3] for r in rows[-12:]]
        lows=[d*r[3 if d==1 else 2] for r in rows[-12:]]
        level=max(highs)
        width=level-min(lows)
        hits=[j for j,v in enumerate(highs) if level-v<=width*.12]
        out["press_"+key]=bool(width>0 and hits[-1]-hits[0]>=4 and hits[-1]>=9 and
            any(i not in hits for i in range(hits[0],hits[-1])) and
            min(lows[:4])<min(lows[4:8])<min(lows[8:]) and level-d*closes[-1]<=width*.25)
    return out


def rank(r,d):
    f=r["frames"]
    one=f["1m"]
    h=r["history"]
    if not (one.get("volume_multiple",0)>=1.25 and d*(one["close"]-one["vwap20"])>0):
        return None,"volume_or_price"
    wt=one.get("wt") or {}
    ppo=(f["3m"].get("ppo") or {})
    if not wt or not ppo:return None,"oscillator_data"
    cross=d*wt["cross"]
    if cross<0 and wt["extreme"]:return None,"opposite_extreme"
    # PPO replaces, rather than adds to, MACD as short momentum evidence.
    wave=cross>0 and wt["extreme"]>=53
    momentum=d*ppo["delta"]>0 and d*wt["delta"]>0
    pressure=one.get("press_high" if d==1 else "press_low",False)
    if not (wave or (pressure and momentum)):return None,"no_turn_or_pressure"
    side="resistance" if d==1 else "support"
    zones=list(h[side])
    removed=[]
    if h.get("direction")==d and (h.get("pressure_of_7") or 0)>=5 and momentum:
        # Only a single explicitly thin zone. Keep all swings, pivots and unknowns.
        nearest=min(zones,key=lambda z:d*z[0 if d==1 else 1],default=None)
        if nearest and len(nearest)>=4 and nearest[3]=="thin" and nearest[2]<2:
            k="swing_high" if d==1 else "swing_low"
            protected=[f[t].get(k) for t in ("5m","15m","1h","4h") if t in f]
            protected+=h.get("pivots",{}).get("above" if d==1 else "below",[])
            if not any(v is not None and nearest[0]<=v<=nearest[1] for v in protected):
                zones.remove(nearest)
                removed.append(nearest[:2])
    return dict(r,history={**h,side:zones}),dict(wave=wave,pressure=pressure,thin=removed)
