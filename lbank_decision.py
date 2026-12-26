"""BTC evidence and paired paper outcomes. Never submits orders or messages."""
import lbank_alert_audit
import json, logging, math, os, shutil, sqlite3
from contextlib import closing

LOG=logging.getLogger("btc_decision")
WINDOWS=(5,15,30,60)
FRAMES=("1m","3m","5m","15m","1h","4h")


def extra(rows,rs):
    if len(rows)<21:
        return {}
    pairs=list(zip(rows[-21:-1],rows[-20:]))
    obv=sum((int(b[4]>a[4])-int(b[4]<a[4]))*b[5] for a,b in pairs)
    pos=neg=0
    for a,b in pairs[-14:]:
        x,y=sum(a[2:5])/3,sum(b[2:5])/3
        if y>x: pos+=y*b[5]
        if y<x: neg+=y*b[5]
    s=rs[-14:]
    stoch=None
    if len(s)==14 and all(v is not None for v in s) and max(s)>min(s):
        stoch=100*(s[-1]-min(s))/(max(s)-min(s))
    return dict(obv_change20=obv,mfi14=100*pos/(pos+neg) if pos+neg else None,stoch_rsi14=stoch)


def evidence(r):
    tr=r.get("trend") or {}
    missing=["trade_cvd","liquidations"]
    scores={}
    for k in FRAMES:
        f=r["frames"].get(k) or {}
        a=(tr.get("frames") or {}).get(k) or {}
        if f.get("status")!="fresh":
            missing.append(k+".fresh")
            continue
        if a.get("ready") and a.get("score") is not None:
            scores[k]=a["score"]
        else:
            missing.append(k+".trend")
        for obj,keys in ((f,"ema.21 macd.hist rsi.14 bb atr14 volume_multiple vwap20 divergence fib_from_low mfi14 obv_change20 stoch_rsi14"),
                         (a,"dmi.adx dmi.plus_di dmi.minus_di ichimoku.cloud_b")):
            for key in keys.split():
                v=obj
                for p in key.split("."):
                    v=v.get(p) if isinstance(v,dict) else None
                if v is None: missing.append(k+"."+key)
    for key in ("open_interest","funding_forecast","depth"):
        if not r.get(key) and r.get(key)!=0: missing.append(key)
    side=0
    for d in (-1,1):
        if (all(d*scores.get(k,0)>=2 for k in ("3m","5m","15m"))
            and "1h" in scores and d*scores["1h"]>=0 and d*scores.get("4h",0)>-3):
            side=d
    return dict(bias=side,scores=scores,missing=missing,guard=tr.get("guard_reason"),
                center_guard=tr.get("center_guard_reason"))



class BreakWatch:
    """Minute quote study only. Never skip nearby obstacles in live plans."""
    def __init__(self):
        self.points = []
        self.last = 0

    def step(self, t, price, scores):
        if not t or not price or not math.isfinite(price):
            return 0
        if self.points and t <= self.points[-1][0]:
            return 0
        if self.points and t != self.points[-1][0] + 60:
            self.points.clear()
        self.points = (self.points + [(t, price)])[-6:]
        if len(self.points) < 6 or (self.last and t - self.last < 900):
            return 0
        prev = [p for _, p in self.points[:-1]]
        d = 1 if price > max(prev) else -1 if price < min(prev) else 0
        if (d and d * (price - prev[-3]) >= 70
                and d * (scores.get("5m") or 0) >= 2):
            self.last = t
            return d
        return 0


_break_watch = BreakWatch()

def audit(r,review,follow):
    info=evidence(r)
    ctx=review.get("ctx")
    d=info["bias"]
    one=r["frames"]["1m"]
    info.update(audit_version=2,t=one.get("last_close_epoch"),evaluated_at=r["at"],price=r["quote"],state=review["decision"],
                refresh=review.get("refresh",False),side=review["side"],checks=review.get("checks",{}),patterns=ctx["tags"] if ctx else None,
                stop=review.get("stop"),target=review.get("target"),paper=0)
    # Keep both hypothetical directions for post-event research only.
    # An audit error must never interrupt the existing decision log.
    try:
        info["prebreak_diag"]={str(side):follow.prebreak_diagnostic(r,side) for side in (-1,1)}
    except (KeyError,TypeError,ValueError,IndexError,ArithmeticError,AttributeError):
        info["prebreak_diag"]={"error":"incomplete"}
    if review.get("pressure"):
        info.update(pressure=review["pressure"],pressure_entry=review.get("pressure_entry",False))
    if d and r.get("ready") and not r.get("signal_conflict"):
        s=follow.start(r,d)
        if s:
            stage,why=follow.assess(r,s,early=True)
            info["paper_gate"]=why if stage!="pass" else "pass"
            info["room"]=round(d*(s["t1"]-r["quote"]),1)
            if stage=="pass":
                info.update(paper=d,paper_stop=s["stop"],paper_target=s["t1"])
        else:
            info["paper_gate"]="no_target"
    try:
        info["break_watch"] = _break_watch.step(info["t"], info["price"], info["scores"])
        if info["break_watch"]:
            LOG.info("BTC_BREAK_WATCH t=%s side=%s price=%s notify=false",
                     info["t"], info["break_watch"], info["price"])
    except Exception as exc:
        LOG.warning("BREAK_WATCH_ERROR type=%s", type(exc).__name__)
    LOG.info("BTC_DECISION_V2 %s",json.dumps(info,ensure_ascii=False,separators=(",",":"),allow_nan=False))
    if ctx:
        save(review["path"],info,ctx["rows"])


def outcome(rows,t,n,d,sl,tp):
    # Skip partial decision minute. Require every subsequent full candle.
    seq=[rows.get(t+60*i) for i in range(1,n+1)]
    if None in seq: return {"status":"gap"}
    e=seq[0][1]
    if not d: return dict(status="flat",move=seq[-1][4]-e)
    hi=lo=0
    status="time"
    for row in seq:
        a,b=sorted(d*(x-e) for x in row[2:4])
        hi=max(hi,b)
        lo=min(lo,a)
        x=row[4]
        if sl and tp:
            if d*(e-sl)<=0 or d*(tp-e)<=0:return {"status":"outside"}
            stop=a<=d*(sl-e)
            target=b>=d*(tp-e)
            if stop and target:return {"status":"ambiguous"}
            if stop or target:
                status,x=("stop",sl) if stop else ("target",tp)
                break
    return dict(status=status,mfe=round(hi,2),mae=round(lo,2),
                net=round(d*(x-e)-.0006*(e+x)-.0001*e-.0002*x,3))


def save(path,info,bars):
    t=info["t"]
    if shutil.disk_usage(os.path.dirname(os.path.abspath(path))).free<32*1024**2:
        LOG.warning("BTC_AUDIT_LOW_SPACE")
        return
    rows={r[0]:r for r in bars}
    with closing(sqlite3.connect(path,timeout=.15)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS paired_v2(t INTEGER PRIMARY KEY,data TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS outcomes_v2(t INTEGER,n INTEGER,data TEXT,PRIMARY KEY(t,n))")
        if t%900==0:
            for tab in ("paired_v2","outcomes_v2"):
                db.execute("DELETE FROM "+tab+" WHERE t<?",(t-14*86400,))
        # Keep complete diagnostics in runtime logs; retain only reason codes
        # in the 14-day SQLite study to limit storage growth.
        stored=dict(info)
        if "prebreak_diag" in stored:
            stored["prebreak_diag"]={k:{"blocks":p.get("blocks",["unknown"])}
                for k,p in stored["prebreak_diag"].items() if isinstance(p,dict)}
        db.execute("INSERT OR IGNORE INTO paired_v2 VALUES(?,?)",(t,json.dumps(stored,ensure_ascii=False)))
        recent=db.execute("SELECT t,data FROM paired_v2 WHERE t>=? AND t<? ORDER BY t",(t-600,t-300))
        lbank_alert_audit.missed_window(rows,[(ts,json.loads(blob)) for ts,blob in recent],t)
        for n in WINDOWS:
            due=t-(n+1)*60
            for at,data in db.execute("""SELECT t,data FROM paired_v2 p WHERE t BETWEEN ? AND ?
                AND NOT EXISTS(SELECT 1 FROM outcomes_v2 o WHERE o.t=p.t AND o.n=?)""",(t-90*60,due,n)).fetchall():
                v=json.loads(data)
                live=v["side"] if v["state"]=="sent" else 0
                arms={"prior_local":(0 if v.get("refresh") else live,v["stop"],v["target"]),
                      "live":(live,v["stop"],v["target"]),
                      "paper":(v["paper"],v.get("paper_stop"),v.get("paper_target")),
                      "bias":(v["bias"],None,None)}
                if v.get("break_watch"):
                    arms["break_watch"]=(v["break_watch"],None,None)
                if v.get("pressure"):
                    arms["pressure_"+v["pressure"]["phase"]]=(-1,None,None)
                    if v.get("pressure_entry"):arms["prior_local"]=(0,None,None)
                result={k:outcome(rows,at,n,*params) for k,params in arms.items()}
                db.execute("INSERT INTO outcomes_v2 VALUES(?,?,?)",(at,n,json.dumps(result)))
                LOG.info("BTC_PAIRED_V2 t=%d n=%d state=%s overlapping=true per_btc=true %s",at,n,v["state"],result)
