"""Read-only V3 candles. No mixing of mark, trade and spot series."""
import json
import logging
import math
import os
import statistics
import threading
import time
import urllib.request
from lbank_trend_engine import frame_evidence

LOG=logging.getLogger("lbank_history")
PERIOD={"1h":3600,"4h":14400,"1d":86400}
URL="https://openapi.lbank.com/api/v3/market/kline"
CACHE={}
WIDTH=50


def page(category,tf,n,until):
    args={"category":category,"symbol":"BTCUSDT" if category=="linear" else "btc_usdt",
          "interval":tf,"limit":n}
    if category=="linear": args["type"]="mark"
    if until:
        args.update(startTime=(until-n*PERIOD[tf])*1000,endTime=until*1000-1)
    req=urllib.request.Request(URL,data=json.dumps(args).encode(),
        headers={"Content-Type":"application/json","ex-timestamp":str(time.time_ns()),"User-Agent":"LBankHistory/1.0"})
    with urllib.request.urlopen(req,timeout=7) as res:
        obj=json.loads(res.read(1800000))
    if str(obj.get("code"))!="200":
        raise ValueError("api_"+str(obj.get("code"))[:12])
    return obj["data"]["list"]


def normalize(raw,step,now):
    out={}
    for r in raw:
        ms=int(r["timestamp"])
        t=ms//1000
        if ms%1000 or t<1500000000: raise ValueError("timestamp")
        if t+step>now: continue
        o,h,l,c,v,a=[float(r.get(k) or 0) for k in ("open","high","low","close","qty","amount")]
        if not (all(map(math.isfinite,(o,h,l,c,v,a))) and 0<l<=min(o,c)<=max(o,c)<=h and min(v,a)>=0):
            raise ValueError("ohlcv")
        row=[t,o,h,l,c,v,a]
        if t in out and out[t]!=row: raise ValueError("duplicate")
        out[t]=row
    return out


def collect(category,tf,need,now,old=()):
    step=PERIOD[tf]
    data={r[0]:r for r in old}
    until=None
    tail=[]
    for i in range(14):
        n=min(1000 if (category,tf) in (("spot","4h"),("linear","1d")) else 200,need+1 if not old or i else 12)
        raw=page(category,tf,n,until)
        if not raw and not i:
            raw=page(category,tf,n,now//step*step)
        try:
            part=normalize(raw,step,now)
        except ValueError:
            if tail: break
            raise
        if not part: break
        data.update(part)
        end=max(data)
        if end+step<=now-step: raise ValueError("stale")
        tail=[]
        while end in data and len(tail)<need:
            tail.append(data[end]);end-=step
        if len(tail)>=need or (until and tail[-1][0]>=until): break
        until=tail[-1][0]
        time.sleep(.22)
    if not tail: raise ValueError("empty")
    return tail[::-1]


def profile(rows,days,step,width=WIDTH):
    n=86400*days//step
    rows=rows[-n:]
    if len(rows)!=n or any(b[0]-a[0]!=step for a,b in zip(rows,rows[1:])):
        return None
    if sum(r[5]>0 for r in rows)<.95*n: return None
    bins={}
    for _,o,h,l,c,v,_ in rows:
        lo=math.floor(l/width);hi=math.floor(h/width)
        if hi-lo>5000: raise ValueError("range")
        for j in range(lo,hi+1):
            share=1 if l==h else (min(h,(j+1)*width)-max(l,j*width))/(h-l)
            if share>0: bins[j]=bins.get(j,0)+v*share
    center=max(bins,key=bins.get)
    keys=sorted(bins)
    med=statistics.median(bins.values())
    nodes={"HVN":[],"LVN":[]}
    for j in keys:
        if j-1 not in bins or j+1 not in bins: continue
        v=bins[j]
        if v>=1.5*med and v>bins[j-1] and v>=bins[j+1]: nodes["HVN"].append(j)
        if v<=.5*med and v<bins[j-1] and v<=bins[j+1]: nodes["LVN"].append(j)
    return dict(poc=center,bins=bins,median=med,nodes=nodes,width=width,through=rows[-1][0]+step)


def refresh(now):
    series=dict(CACHE.get("series",{}))
    for cat,tf,n in [("linear","4h",550),("linear","1d",250),("linear","1h",2160),("spot","4h",540),("spot","1h",2160)]:
        if cat=="spot" and usable({k:v for k,v in series.items() if k[0]=="linear"},now): break
        key=(cat,tf)
        if current(series,key,now) and len(series[key])>=n: continue
        try:
            rows=collect(cat,tf,n,now,series.get(key,[]))
            series[key]=rows
            LOG.info("HISTORY_FETCH %s %s count=%d last=%s nonzero=%d",cat,tf,len(rows),rows[-1][:5],sum(r[5]>0 for r in rows))
        except Exception as exc:
            LOG.warning("HISTORY_FETCH_ERROR %s %s %s %s",cat,tf,type(exc).__name__,str(exc)[:80])
        time.sleep(.25)
    prof={}
    for days in (7,30,90):
        for key in choices():
            if not current(series,key,now): continue
            p=profile(series[key],days,PERIOD[key[1]])
            if p:
                prof[days]=(key,p)
                break
    global_snapshot=dict(series=series,profiles=prof)
    CACHE.update(global_snapshot)
    LOG.info("HISTORY_READY %s",[(d,k,p["poc"]*WIDTH) for d,(k,p) in prof.items()])


def choices():
    return (("linear","1h"),("linear","4h"),("spot","1h"),("spot","4h"))


def current(series,key,now):
    rows=series.get(key)
    step=PERIOD[key[1]]
    return bool(rows and 0<=now-rows[-1][0]-step<step)


def usable(series,now):
    return any(current(series,k,now) and len(series[k])>=7776000//PERIOD[k[1]] and
               sum(r[5]>0 for r in series[k])>=.95*len(series[k]) for k in choices())


def worker():
    while True:
        try: refresh(int(time.time()))
        except Exception: LOG.exception("HISTORY_ERROR")
        time.sleep(180 if len(CACHE.get("profiles",{}))<3 else min(900,3610-time.time()%3600))


def start():
    if os.getenv("LBANK_HISTORY_V3")=="true":
        threading.Thread(target=worker,name="lbank-market-history",daemon=True).start()


def extension(rows,atr):
    if len(rows)<13 or not atr or atr<=0: return None
    prev=rows[-13:-1]
    h=max(x[2] for x in prev);l=min(x[3] for x in prev)
    c=rows[-1][4]
    d=1 if c>h else -1 if c<l else 0
    if not d or h<=l: return None
    line=h if d>0 else l
    return {"direction":d,"level":line,"fib":[round(line+d*k*(h-l),1) for k in (.272,.618)],
            "atr":[round(line+d*k*atr,1) for k in (1,2)],"close":c}


def zone(j,w=WIDTH):
    return [j*w,(j+1)*w]


def assess(report,snap):
    now=report["at"];q=report["quote"];trend=dict((report.get("trend") or {}).get("frames",{}))
    for tf in ("5m","15m"):
        if tf not in trend:
            item=snap["intervals"][tf]
            n=item.get("consecutive_latest_bars",0) if item.get("status")=="fresh" else 0
            trend[tf]=frame_evidence(item["bars"][-n:]) if n else {}
    out={"mark":{},"profiles":{},"extensions":{}}
    series=CACHE.get("series",{})
    levels=set()
    for tf in ("4h","1d"):
        key=("linear",tf)
        if tf=="4h" and len(series.get(key,()))<78 and current(series,("spot",tf),now):
            key=("spot",tf)
        if not current(series,key,now): continue
        bars=series[key]
        f=frame_evidence(bars)
        out["mark"][tf]=dict(source=key[0],count=len(bars),through=bars[-1][0]+PERIOD[tf],close=bars[-1][4],
            score=f.get("score"),votes=f.get("votes"),adx=f.get("dmi",{}).get("adx"),
            ema21=f.get("ema21"),cloud=f.get("cloud_ready",False))
        for i in range(2,len(bars)-2):
            for ix,fn in [(2,max),(3,min)]:
                x=bars[i][ix]
                if x==fn(r[ix] for r in bars[i-2:i+3]):levels.add(x)
    out["pivots"]={"below":sorted((x for x in levels if x<q),reverse=True)[:3],
                   "above":sorted(x for x in levels if x>q)[:3]}
    for days,(key,p) in CACHE.get("profiles",{}).items():
        if not 0<=now-p["through"]<PERIOD[key[1]]: continue
        near={}
        for label,js in p["nodes"].items():
            near[label]=[zone(j) for j in ([j for j in js if (j+1)*WIDTH<=q][-2:]+[j for j in js if j*WIDTH>q][:2])]
        idx=math.floor(q/WIDTH)
        out["profiles"][days]=dict(source=key,through=p["through"],POC=zone(p["poc"]),
            local_ratio=round(p["bins"][idx]/p["median"],2) if idx in p["bins"] else None,**near)
    for tf in ("5m","15m"):
        data=snap["intervals"][tf]
        if data["status"]!="fresh" or data["consecutive_latest_bars"]<13:continue
        z=extension(data["bars"],report["frames"][tf]["atr14"])
        if z:out["extensions"][tf]=z
    a=trend["5m"];b=trend["15m"];dm=a.get("dmi",{})
    d=1 if (a.get("score") or 0)>=3 else -1 if (a.get("score") or 0)<=-3 else 0
    conditions=[d*(b.get("score") or 0)>=2,(dm.get("adx") or 0)>=20,(dm.get("adx_slope") or 0)>0,
                d*(dm.get("spread") or 0)>12,d*(a.get("macd_hist_slope") or 0)>0,
                (report["frames"]["5m"].get("volume_multiple") or 0)>=1.5,
                (a.get("bb_width_slope") or 0)>0]
    pressure=sum(conditions) if d else 0
    out.update(direction=d,pressure_of_7=pressure)
    zones={}
    for days,p in out["profiles"].items():
        for row in p["HVN"]+[p["POC"]]: zones.setdefault(row[0],set()).add(days)
    for price in levels:
        if abs(price-q)<q*.05:zones.setdefault(int(price//WIDTH)*WIDTH,set())
    for side,name in ((-1,"support"),(1,"resistance")):
        entries=[]
        for start in sorted(zones,reverse=side==-1):
            if side*(start-q)<=0 and side*(start+WIDTH-q)<=0:continue
            touches=sum(start<=x<start+WIDTH for x in levels)
            strength=len(zones[start])+min(touches,2)
            state="contested" if strength>=2 else "thin" if pressure>=5 and side==d else "uncertain"
            entries.append([start,start+WIDTH,strength,state])
            if len(entries)>=4:break
        out[name]=entries
    return out


def context(result):
    if not result:return ""
    parts=[]
    if result.get("mark"):
        parts.append("추세 "+ " / ".join(("현물 " if v["source"]=="spot" else "표시가 ")+k+" "+str(v["score"]) for k,v in result["mark"].items()))
    p=result.get("profiles",{}).get(7)
    if p:parts.append(("현물" if p["source"][0]=="spot" else "선물")+" 7일 추정 POC %d~%d"%tuple(p["POC"]))
    if not parts:return ""
    return "\n"+" · ".join(parts)
