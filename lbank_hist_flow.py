"""Signed histogram momentum on consecutive completed candles."""
from math import isfinite


def zone(line,signal):
    """Slow trend context, separate from the sign of line minus signal."""
    if not all(isinstance(x,(float,int)) and isfinite(x) for x in (line,signal)):
        return 0
    return 1 if min(line,signal)>0 else -1 if max(line,signal)<0 else 0


def timing_vote(mac):
    sign=(mac["hist"]>0)-(mac["hist"]<0)
    momentum=mac.get("sustained") or (0 if mac.get("toward") else sign)
    context=zone(mac.get("line"),mac.get("signal"))
    # A correction does not by itself confirm an opposite trend.
    return 0 if momentum*context<0 else momentum


def flow(values):
    if len(values)<3 or not all(isfinite(x) for x in values[-3:]):
        return {}
    a,b,c=values[-3:]
    # A single move is evidence, not a confirmed approach. A cross is separate.
    toward=1 if b<c<0 else -1 if b>c>0 else 0
    sustained=toward if toward*(b-a)>0 else 0
    cross=1 if b<=0<c else -1 if b>=0>c else 0
    return dict(delta=c-b,accel=(c-b)-(b-a),toward=toward,
                sustained=sustained,cross=cross)


def evidence(mac,rows,ema,pivots):
    if len(mac)<9:
        return None
    h=[mac[i-1]-ema(mac[:i],9) for i in range(9,len(mac)+1)]
    result=dict(line=mac[-1],signal=ema(mac,9),hist=h[-1],**flow(h))
    result["zone"]=zone(result["line"],result["signal"])
    # Confirm price pivots with two later closes. Align histogram by candle.
    recent=rows[-len(h):]
    div=0
    for high,k,d in ((True,2,-1),(False,3,1)):
        pp=pivots(recent,k,high)
        if len(pp)>=2:
            a,b=pp[-2:]
            if b>=len(h)-12 and d*(recent[b][k]-recent[a][k])<0 and d*(h[b]-h[a])>0:
                div+=d
    result["div"]=div
    return result


def leading(frames,d):
    """Allow one lagging frame if faster momentum and the other frame agree."""
    m={k:frames[k].get("macd") or {} for k in ("1m","3m","5m","15m")}
    if any(v.get("div")==-d or v.get("sustained")==-d for v in m.values()):
        return False
    for k in ("1m","3m","5m","15m"):
        hist=m[k].get("hist")
        if not isinstance(hist,(int,float)) or not isfinite(hist):
            return False
        if k in ("1m","3m") and d*hist<=0:
            return False
    return any(m[k].get("sustained")==d and d*m[k]["hist"]<0 and d*m[other]["hist"]>0
               for k,other in (("5m","15m"),("15m","5m")))
