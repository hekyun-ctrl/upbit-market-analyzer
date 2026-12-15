"""Closed-bar BTC market analogues, independent of the execution rules."""
import json
import logging
import math
import sqlite3
from contextlib import closing
from statistics import mean

LOG = logging.getLogger("btc_review")


def line(points, end):
    mid = mean(i for i, y in points)
    avg = mean(y for i, y in points)
    slope = sum((i-mid)*(y-avg) for i,y in points)/sum((i-mid)**2 for i,y in points)
    return avg+slope*(end-mid), slope


def shape(rows):
    """Fit confirmed pivots only. Labels are hypotheses, never entry triggers."""
    hs,ls,cs = ([float(r[j]) for r in rows] for j in (2,3,4))
    n = len(cs)
    scale = max(1,mean(h-l for h,l in zip(hs[-14:],ls[-14:])))
    tags = []
    levels = {}
    for d,series in [(1,hs),(-1,ls)]:
        pts = [(i,p) for i,p in enumerate(series) if 2<=i<n-2 and
               all(d*(p-series[k])>0 for k in (i-2,i-1,i+1,i+2))]
        if len(pts)<2:
            continue
        a,b = pts[-2:]
        if b[0]-a[0]>=5 and abs(a[1]-b[1])<=scale*.45:
            neck = min(ls[a[0]+1:b[0]]) if d>0 else max(hs[a[0]+1:b[0]])
            if d*(a[1]-neck)>scale and d*(cs[-1]-neck)<0:
                tags.append("쌍봉" if d>0 else "쌍바닥")
        if len(pts)>=3:
            left,head,right = pts[-3:]
            if (abs(left[1]-right[1])<scale*.6 and
                    min(d*(head[1]-v[1]) for v in (left,right))>scale*.7):
                tags.append("헤드앤숄더 후보" if d>0 else "역헤드앤숄더 후보")
        levels[d]=line(pts[-4:],n-1)
    if len(levels)==2:
        (top,u),(base,l)=levels[1],levels[-1]
        margin=scale*.012
        if top>base and l-u>margin:
            if abs(l)<margin and u<-margin:
                tags.append("하락삼각형")
            elif abs(u)<margin and l>margin:
                tags.append("상승삼각형")
            elif u<-margin and l>margin:
                tags.append("대칭삼각형")
            elif u>margin:
                tags.append("상승쐐기")
            elif l<-margin:
                tags.append("하락쐐기")
    push=cs[-9]-cs[-16]
    drift=cs[-1]-cs[-9]
    if abs(push)>scale*3 and push*drift<0 and abs(drift)<abs(push)*.5 and max(hs[-8:])-min(ls[-8:])<abs(push)*.7:
        tags.append("상승깃발 후보" if push>0 else "하락깃발 후보")
    return tags,levels


def context(rows, report):
    data = [tuple(map(float,r[:6])) for r in rows[-90:]]
    t=report["frames"]["1m"]["last_close_epoch"]
    if (len(data)<5 or data[-1][0]+60!=t or
        any(b[0]-a[0]!=60 for a,b in zip(data,data[1:])) or
        any(len(r)!=6 or not all(map(math.isfinite,r)) or r[3]<=0 or
            not r[3]<=min(r[1],r[4])<=max(r[1],r[4])<=r[2] for r in data)):
        return None
    publish(data,report,t)
    if len(data)<35:
        LOG.info("CASE_WARMUP available=%d required=35 early_ready=true",len(data))
        return None
    tags,levels=shape(data[-45:])
    last=data[-1]
    q=report["quote"]
    c=last[4]
    prior=data[-2][4]
    prior2=data[-3][4]
    high=max(r[2] for r in data[-22:-2])
    low=min(r[3] for r in data[-22:-2])
    movement=0
    if c>high:
        tags.append("돌파 지속" if prior>high else "저항 돌파")
        movement=1
    elif c<low:
        tags.append("회복 실패" if prior<low else "지지 이탈")
        movement=-1
    elif last[2]>high or prior>high:
        tags.append("상단 돌파 실패")
        movement=-1
    elif last[3]<low or prior<low:
        tags.append("하단 이탈 후 회복")
        movement=1
    if last[5]>mean(r[5] for r in data[-21:-1]) and (c-prior)*(prior-prior2)>0 and abs(c-prior)>abs(prior-prior2):
        movement=1 if c>prior else -1
        tags.insert(0,"상승 가속" if movement==1 else "하락 가속")
    return dict(t=int(t),tags=tags,lines=levels,side=movement,
                price=q,high=high,low=low,rows=data)


def note(ctx,d):
    if not ctx:
        return ""
    tags=" · ".join(ctx["tags"][:3]) or "뚜렷한 패턴 없음"
    caution="반대 방향 움직임 · 추격 주의" if d*ctx["side"]<0 else "가까운 지지·저항과 비용 확인"
    return f"\n1분봉 참고 · {tags}\n{caution}"


def record(path,ctx,decision,side,stop=None,target=None):
    # Fixed 15 closed minutes, beginning with the first full minute after
    # evaluation. No inference about fills, leverage or account returns.
    t=ctx["t"]
    rows={r[0]:r for r in ctx["rows"]}
    with closing(sqlite3.connect(path,timeout=.1)) as db,db:
        db.execute("""CREATE TABLE IF NOT EXISTS reviews(
          t INTEGER PRIMARY KEY, decision TEXT, side INTEGER, tags TEXT,
          price REAL, favorable REAL, adverse REAL, net_move REAL, status TEXT,stop REAL,target REAL,first_hit TEXT)""")
        db.execute("CREATE INDEX IF NOT EXISTS review_status ON reviews(status,t)")
        db.execute("INSERT OR IGNORE INTO reviews VALUES(?,?,?,?,?,NULL,NULL,NULL,'pending',?,?,NULL)",
                   (t,decision,side,json.dumps(ctx["tags"],ensure_ascii=False),ctx["price"],stop,target))
        for at,d,sl,tp in db.execute("SELECT t,side,stop,target FROM reviews WHERE status='pending' AND t<=?",(t-960,)).fetchall():
            seq=[rows.get(at+i*60) for i in range(1,16)]
            if None in seq or d not in (-1,1):
                db.execute("UPDATE reviews SET status=? WHERE t=?",("gap" if None in seq else "neutral",at))
                continue
            entry=seq[0][1]
            moves=[d*(p-entry) for r in seq for p in r[2:4]]
            exit_price=seq[-1][4]
            net=d*(exit_price-entry)-.0006*(entry+exit_price)-.0003*entry
            first="unavailable"
            if sl and tp:
                first="neither"
                for row in seq:
                    stop_hit=any(d*(p-sl)<=0 for p in row[2:4])
                    target_hit=any(d*(p-tp)>=0 for p in row[2:4])
                    if stop_hit or target_hit:
                        first="ambiguous" if stop_hit and target_hit else ("stop" if stop_hit else "target")
                        break
                LOG.info("CASE_LEVELS t=%s first_full_bars_only=true first=%s",at,first)
            db.execute("UPDATE reviews SET first_hit=?,favorable=?,adverse=?,net_move=?,status='done' WHERE t=?",
                       (first,max(moves),min(moves),net,at))
        if t%900==0:
            db.execute("DELETE FROM reviews WHERE t<?",(t-90*86400,))
            stats=db.execute("""SELECT decision,side,count(*),round(avg(net_move),1),
                round(avg(adverse),1) FROM reviews WHERE status='done' AND t>=?
                GROUP BY decision,side""",(t-7*86400,)).fetchall()
            LOG.info("CASE_OUTCOMES_15M overlapping_windows=true groups=%s",stats)
    LOG.info("CASE_REVIEW t=%d decision=%s direction=%s patterns=%s lines=%s",
             t,decision,side,ctx["tags"],ctx["lines"])


def similar(path,ctx,d):
    if not ctx["tags"]:
        return ""
    with closing(sqlite3.connect(path,timeout=.05)) as db:
        # Select non-overlapping examples of the same leading pattern.
        examples=[]
        cutoff=ctx["t"]-960
        for t,tags,net in db.execute("""SELECT t,tags,net_move FROM reviews
                WHERE status='done' AND side=? AND t<=? ORDER BY t DESC LIMIT 3000""",(d,cutoff)):
            if t<=cutoff and json.loads(tags)[:1]==ctx["tags"][:1]:
                examples.append(net)
                cutoff=t-960
                if len(examples)>=50:
                    break
    if len(examples)<20:
        return ""
    return f"\n유사 사례 {len(examples)}건 · 15분 비용 반영 모의 평균 {mean(examples):+.1f}달러/BTC"


def num(x):
    try:
        return f"{float(x):,.1f}" if math.isfinite(float(x)) else "—"
    except (TypeError,ValueError):
        return "—"


def indicators(r,d):
    frames=r.get("frames") or {}
    trend=(r.get("trend") or {}).get("frames") or {}
    lines=["마감봉 근거 · 참고용 · — 자료 부족"]
    against=[]
    for k in ("1m","3m","5m","15m","1h","4h"):
        f=frames.get(k) or {}
        a=trend.get(k) or {}
        label=k.replace("m","분").replace("h","시간")
        if f.get("status")!="fresh":
            lines.append(label+" —")
            continue
        score=a.get("score") if a.get("ready") else None
        if score is not None and score*d<0:
            against.append(label)
        lines.append(label+" RSI14 "+num((f.get("rsi") or {}).get("14"))+
                     " · MACD히스토 "+num((f.get("macd") or {}).get("hist"))+
                     " · ADX "+num((a.get("dmi") or {}).get("adx"))+
                     " · 추세점수 "+num(score))
    lines.append("반대 점수 시간대 "+(", ".join(against) or "확인된 항목 없음"))
    for k,title in (("1m","1분"),("15m","15분")):
        f=frames.get(k) or {}
        if f.get("status")!="fresh":
            continue
        def values(obj,keys):
            return " / ".join(num((obj or {}).get(key)) for key in keys.split())
        a=trend.get(k) or {}
        lines.extend([title+" EMA9/21/50/200 "+values(f.get("ema"),"9 21 50 200"),
                      "RSI7/9 "+values(f.get("rsi"),"7 9")+" · MACD/신호 "+values(f.get("macd"),"line signal"),
                      "볼린저 하/중/상 "+" / ".join(map(num,f.get("bb") or [None])),
                      "VWAP20 "+num(f.get("vwap20"))+" · ATR14 "+num(f.get("atr14"))+" · 거래량 배수 "+num(f.get("volume_multiple")),
                      "일목 전환/기준/구름A/B "+values(a.get("ichimoku"),"tenkan kijun cloud_a cloud_b"),
                      "DI+/DI− "+values(a.get("dmi"),"plus_di minus_di")+" · 다이버전스 "+
                      {"bullish":"상승","bearish":"하락","none":"없음"}.get(f.get("divergence"),"—"),
                      "피보나치 38.2/50/61.8 "+values(f.get("fib_from_low"),"0.382 0.5 0.618"),
                      "구간 저점/고점 "+values(f,"swing_low swing_high")])
    b=r.get("depth") or {}
    lines.append("호가 차이(bp) "+num(b.get("spread_bps"))+" · 5단 불균형 "+num(b.get("depth_imbalance5")))
    if r.get("funding_forecast") is not None:
        lines.append(f"예상 펀딩률 {float(r['funding_forecast'])*100:.4f}%")
    return "\n"+"\n".join(lines)


# One atomic snapshot shared by the minute observer and the native stream.
boundary = None


def publish(data,report,t):
    global boundary
    f=report["frames"]
    if f["1m"].get("status")!="fresh":
        return
    hi=max(r[2] for r in data[-5:])
    lo=min(r[3] for r in data[-5:])
    levels=set()
    for k in ("5m","15m","1h"):
        frame=f.get(k,{})
        if frame.get("status")=="fresh":
            for key in ("swing_low","swing_high"):
                p=frame.get(key)
                if p and math.isfinite(p):
                    levels.add(p)
    for i in range(2,len(data)-2):
        for j,d in ((2,1),(3,-1)):
            p=data[i][j]
            if all(d*(p-data[x][j])>0 for x in (i-2,i-1,i+1,i+2)):
                levels.add(p)
    buffer=max(5,min(25,(f["1m"].get("atr14") or 50)*.12))
    boundary=(int(t),lo,hi,buffer,tuple(sorted(levels)),data[-1][4])
