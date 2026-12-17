"""Closed BTC minute windows only. Separate structure from entry eligibility."""
from math import isfinite
from statistics import median


def shape(windows, closes, atr):
    # Four disjoint five-minute ranges. Require a bounce between separate tests.
    lows=[x[0] for x in windows]
    highs=[x[1] for x in windows]
    band=.55*atr
    floor=median([min(lows[:2]),min(lows[1:3]),lows[3]])
    hits=[i for i,p in enumerate(lows) if abs(p-floor)<=band]
    if 0 not in hits or 3 not in hits or len(hits)<3 or min(lows)<floor-band:
        return
    # Multiple adjacent lows during one visit count only once.
    visits=0
    armed=True
    for c in closes:
        if armed and c<=floor+band:
            visits+=1
            armed=False
        elif c>=floor+1.1*atr:
            armed=True
    if visits<2:return
    if max(closes[5:15])<floor+atr or min(closes[:15])<floor-band:
        return
    middle=max(highs[1:3])
    if not highs[0]>middle+.1*atr>highs[3]+.2*atr:
        return
    rebounds=[max(closes[i:i+5])-floor for i in (0,10,15)]
    if not rebounds[0]>rebounds[1]>rebounds[2]>0:
        return
    if highs[0]<=lows[0]:return
    ratio=(highs[3]-lows[3])/(highs[0]-lows[0])
    if ratio>.8 or not floor-band<=closes[-1]<=floor+.9*atr:
        return
    return dict(level=round(floor,2),visits=visits,tests=len(hits),highs=[highs[0],middle,highs[3]],
                rebounds=[round(x,2) for x in rebounds],width_ratio=round(ratio,3),
                edge=round(floor-band,2),ceiling=highs[3])


def detect(rows,one):
    a=one.get("atr14")
    if not a or not isfinite(a) or a<=0 or len(rows)<20 or one.get("status")!="fresh":
        return
    rows=rows[-26:]
    if rows[-1][0]+60!=one.get("last_close_epoch") or rows[-1][4]!=one.get("close"):
        return
    for i,row in enumerate(rows):
        if ((i and row[0]-rows[i-1][0]!=60) or not all(map(isfinite,row[:5]))
            or not 0<row[3]<=min(row[1],row[4])<=max(row[1],row[4])<=row[2]):
            return
    closes=[row[4] for row in rows]
    def window(end):
        group=rows[end-5:end]
        return min(b[3] for b in group),max(b[2] for b in group)
    return scan(closes,a,window)


def scan(closes,a,window):
    for age in range(min(6,len(closes)-20)+1):
        end=len(closes)-age
        w=[window(i) for i in range(end-15,end+1,5)]
        if not all(w):continue
        info=shape(w,closes[end-20:end],a)
        if not info:continue
        if not age:return dict(info,phase="compression",age=0)
        edge=info["edge"]
        if (max(closes[end:])<=info["ceiling"]+.2*a and min(closes[end-1:-1])>=edge
                and edge-a<=closes[-1]<edge):
            return dict(info,phase="first_break",age=age)


def qualify(r,p,engine):
    f=r["frames"]
    tr=r.get("trend") or {}
    q=r["quote"]
    one=f["1m"]
    pre=p["phase"]=="compression"
    if not all(engine.valid(x) for x in (q,one.get("atr14"),one.get("close"),one.get("volume_multiple"))):return None,"data"
    if not r.get("ready") or r.get("signal_conflict") or not tr.get("ready"):
        return None,"data_or_conflict"
    if pre and not p["edge"]<=q<=p["level"]+.9*one["atr14"]:
        return None,"outside"
    if not pre and not p["edge"]-one["atr14"]<=q<p["edge"]:
        return None,"reclaim_or_chase"
    if any(x.get("triggered") and x.get("direction")==1 for x in r.get("plans",())):
        return None,"opposing_plan"
    for k,limit in (("1m",-2),("3m",-3),("5m",-3),("15m",-1),("1h",0)):
        t=tr.get("frames",{}).get(k,{})
        if (f.get(k,{}).get("status")!="fresh" or not t.get("ready")
                or t.get("score") is None or not isfinite(t["score"]) or t["score"]>limit):
            return None,"trend_"+k
    if (tr.get("timing_direction")!=-1 or tr.get("center_direction") not in (-1,0)
        or tr.get("preferred_direction")==1 or tr.get("macro_direction")==1
        or any(tr.get(k) not in (None,"center_unconfirmed") for k in ("guard_reason","center_guard_reason"))):
        return None,"guard"
    book=r.get("depth") or {}
    bid,ask=book.get("bid"),book.get("ask")
    if not (engine.valid(bid) and engine.valid(ask) and 0<ask-bid<=bid*.0005):
        return None,"book"
    h=r.get("history") or {}
    if "support" not in h or "resistance" not in h:return None,"history"
    s=engine.start(r,-1)
    if not s:return None,"no_target"
    s.update(stop=max(s["stop"],round(p["ceiling"]+.2*one["atr14"],1)),t2=None,pressure=p)
    # Never skip a nearby obstacle to manufacture reward.
    barriers=[f["5m"].get("swing_low")]
    for z in h["support"]:
        if z[0]<=q<=z[1]:return None,"inside_support"
        barriers.append(z[1])
    for b in barriers:
        if engine.valid(b) and b<q:s["t1"]=max(s["t1"],round(b+q*.00015,1))
    stage,why=engine.assess(r,s,early=True)
    if stage!="pass":return None,why
    if not engine.valid(one.get("volume_multiple")) or one["volume_multiple"]<1.25:
        return None,"volume"
    if pre and (tr.get("frames",{})["15m"]["score"]>-3 or
                tr["frames"]["1h"]["score"]>-1 or one["volume_multiple"]<1.5):
        return None,"pre_guard"
    return s,why
