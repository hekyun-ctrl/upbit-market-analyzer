"""Market risk notifications only. No entry, position or order dependencies."""
import logging
import os
import queue
import threading
import time
from collections import deque

LOG = logging.getLogger("lbank_rapid")
LEVELS = ((60, 70), (60, 150), (60, 200), (180, 250), (300, 350))


class Detector:
    def __init__(self):
        self.points = deque()
        self.last = None
        self.since = -1
        self.wick = -1
        self.direction = self.level = 0
        self.peak = 0
        self.prior = None

    def feed(self, start, t, opening, high, low, price, volume):
        if self.points and t < self.points[-1][0]:
            return
        if self.points and t - self.points[-1][0] > 15:
            self.__init__()
        self.points.append((t, price))
        while self.points[0][0] < t - 300:
            self.points.popleft()
        # Successive trade-volume increments, not cumulative bar totals.
        acceleration = False
        if self.prior:
            s, ts, p, v, rate, speed = self.prior
            if start == s and t > ts and volume >= v:
                r = (volume-v)/(t-ts)
                u = (price-p)/(t-ts)
                acceleration = r > rate > 0 and u*speed > 0 and abs(u)>abs(speed)
                self.prior = start,t,price,volume,r,u
            elif start != s or volume < v:
                self.prior = None
        if not self.prior:
            self.prior = start,t,price,volume,0,0
        active = self.last is not None and self.direction != 0 and t-self.last < 300
        if active:
            d = self.direction
            self.peak = max(self.peak, price) if d>0 else min(self.peak, price)
            if d*(self.peak-price) >= 100:
                return self.emit(t,price,-d,1,self.peak,"직전 경보 후 반전",acceleration)
        # Use the current close and time-ordered extrema. Old rolling moves
        # must not reactivate the previous direction immediately after reversal.
        refs = []
        if start > self.since:
            refs.append((60,opening,"1분 시가"))
        for window in (60,180,300):
            pts = [p for ts,p in self.points if ts>=t-window and
                   ts>=self.since]
            for ref in (min(pts),max(pts)):
                refs.append((window,ref,f"최근 {window}초"))
        hits = []
        for window,ref,label in refs:
            delta = price-ref
            side = 1 if delta>0 else -1
            for level,(span,limit) in enumerate(LEVELS,1):
                if span==window and abs(delta)>=limit:
                    hits.append((level,abs(delta),side,ref,label))
        # A wick may have crossed the threshold between two updates.
        if high-low>=LEVELS[0][1] and not active and not hits and self.wick!=start:
            self.wick=start
            return self.emit(t,price,0,1,low,"1분 고저폭",False,high-low)
        if not hits:
            return
        level,_,side,ref,label=max(hits)
        if active and side==self.direction and level<=self.level:
            return
        return self.emit(t,price,side,level,ref,label,acceleration)

    def emit(self,t,price,side,level,ref,label,acceleration,width=None):
        if side:
            if self.direction and side!=self.direction:
                self.since=t
                self.points.clear()
                self.points.append((t,ref))
                self.points.append((t,price))
            self.last,self.level,self.direction,self.peak=t,level,side,price
        kind = {1:"급등",-1:"급락",0:"양방향 변동"}[side]
        if "반전" in label:
            kind="방향 반전 · "+kind
        grade = ("","급변","강한 급변","긴급","연속 급변","추세 가속")[level]
        delta = f"{price-ref:+,.1f}" if width is None else f"{width:,.1f}"
        when = time.strftime("%H:%M:%S",time.gmtime(t+32400))
        extra = "\n가격과 거래량 동반 가속" if acceleration else ""
        pct = 100*(price-ref)/ref if width is None else 100*width/ref
        return (f"[LBank BTCUSDT] {grade} | {kind} {when} 한국시간\n"
                f"{label} {delta} USDT ({pct:+.2f}%) · 현재 {price:,.1f}{extra}\n시장 위험 알림 · 진입 신호 아님")


class Rapid:
    def __init__(self, send):
        self.send=send
        self.detector=Detector()
        self.boundary=None
        self.seen=time.monotonic()
        self.down=False
        self.log_at=0
        self.out=queue.Queue(32)

    def tick(self,bar,now):
        _,start,o,h,l,c,v,_,t=bar
        if not -2<=now-t<=10 or t>=start+60:
            return
        if self.detector.points and t < self.detector.points[-1][0]:
            return
        msg=self.detector.feed(start,t,o,h,l,c,v)
        self.seen=time.monotonic()
        if self.seen >= self.log_at:
            LOG.info("RAPID_ALIVE updated=%s lag=%.2f queued=%s",t,now-t,self.out.qsize())
            self.log_at=self.seen+60
        try:
            import lbank_case_review
            if self.boundary is None:
                from lbank_boundary import Boundary
                self.boundary=Boundary()
            early=self.boundary.tick(t,c,lbank_case_review.boundary)
            if early:
                # Boundary observations are not risk notices. Never append
                # them to a validated detector message or count as delivery.
                LOG.info("BOUNDARY_OBSERVATION joined_rapid=%s notify=false", bool(msg))
        except Exception as exc:
            LOG.error("EARLY_FAILED type=%s",type(exc).__name__)
        if msg:
            LOG.info("RAPID_EVENT updated=%s price=%s level=%s direction=%s",t,c,self.detector.level,self.detector.direction)
            self.out.put_nowait((self.seen,msg))

    def health(self,now):
        down=now-self.seen>=45
        if down!=self.down:
            self.down=down
            LOG.warning("RAPID_HEALTH down=%s",down)
            return "[LBank BTCUSDT] 급변 감시 "+("45초 이상 데이터 중단" if down else "데이터 수신 복구")+" · 운영 알림"

    def worker(self):
        while True:
            try:
                notice=self.health(time.monotonic())
                if notice:
                    LOG.info("RAPID_HEALTH_DELIVERY accepted=%s",self.send(notice))
                try:
                    at,msg=self.out.get(timeout=1)
                except queue.Empty:
                    continue
                if time.monotonic()-at>30:
                    LOG.warning("RAPID_STALE_DROP")
                    continue
                LOG.info("RAPID_DELIVERY accepted=%s",self.send(msg))
            except Exception as exc:
                LOG.error("RAPID_WORKER_ERROR type=%s",type(exc).__name__)
                time.sleep(1)


def start():
    if os.getenv("LBANK_RAPID_ENABLED","true").lower()!="true":
        return None
    from lbank_telegram_transport import TelegramTransport
    rapid=Rapid(TelegramTransport().send)
    threading.Thread(target=rapid.worker,name="rapid-delivery",daemon=True).start()
    LOG.info("RAPID_STARTED thresholds=70/150/200/250/350 watchdog=45")
    return rapid
