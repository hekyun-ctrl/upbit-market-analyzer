"""Market risk notifications only. No entry, position or order dependencies."""
import logging
import os
import queue
import threading
import time
from collections import deque

LOG = logging.getLogger("lbank_rapid")
ONE_RANGE = 70
THREE_NET = 100


class Detector:
    def __init__(self):
        self.bars = deque(maxlen=3)
        self.latest = None
        self.alerted = None
        self.prior = None

    def feed(self, start, t, opening, high, low, price, volume):
        if self.latest is not None and t < self.latest:
            return
        self.latest = t
        if not self.bars or self.bars[-1][0] != start:
            if self.bars and start != self.bars[-1][0] + 60:
                self.bars.clear()
            self.bars.append((start, opening))
            self.prior = None
        if self.alerted == start:
            return
        accelerated = False
        rate = speed = 0
        if self.prior:
            ts, p, v, old_rate, old_speed = self.prior
            if t > ts and volume >= v:
                rate = (volume-v)/(t-ts)
                speed = (price-p)/(t-ts)
                accelerated = (rate > old_rate > 0 and speed*old_speed > 0
                               and abs(speed) > abs(old_speed))
        self.prior = t, price, volume, rate, speed
        width = round(high-low, 8)
        ref = self.bars[0][1]
        triple = len(self.bars) == 3 and abs(round(price-ref, 8)) >= THREE_NET
        single = width >= ONE_RANGE
        if not (single or triple):
            return
        self.alerted = start
        self.rule = "both" if single and triple else "3m_net" if triple else "1m_range"
        if not triple:
            ref = opening
        delta = price-ref
        self.direction = (1 if delta > 0 else -1) if triple or abs(delta) >= ONE_RANGE else 0
        self.level = 1
        kind = {1:"급등",-1:"급락",0:"양방향 변동"}[self.direction]
        label = "연속 3봉 순변동" if triple else "1분 고저폭"
        if single and triple:
            label = f"1분 고저폭 {width:,.1f} · " + label
        amount = f"{delta:+,.1f}" if triple else f"{width:,.1f}"
        pct = 100*(delta if triple else width)/ref
        when = time.strftime("%H:%M:%S",time.gmtime(t+32400))
        extra = "\n가격과 거래량 동반 가속" if accelerated else ""
        return (f"[LBank BTCUSDT] 급변 | {kind} {when} 한국시간\n"
                f"{label} {amount} USDT ({pct:+.2f}%) · 현재 {price:,.1f}{extra}\n시장 위험 알림 · 진입 신호 아님")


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
        if self.detector.latest is not None and t < self.detector.latest:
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
            LOG.info("RAPID_EVENT updated=%s price=%s level=%s direction=%s rule=%s",t,c,self.detector.level,self.detector.direction,self.detector.rule)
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
                from lbank_telegram_transport import record_rapid
                record_rapid(at, msg)
                LOG.info("RAPID_CONTEXT standalone=false")
            except Exception as exc:
                LOG.error("RAPID_WORKER_ERROR type=%s",type(exc).__name__)
                time.sleep(1)


def start():
    if os.getenv("LBANK_RAPID_ENABLED","true").lower()!="true":
        return None
    from lbank_telegram_transport import TelegramTransport
    rapid=Rapid(TelegramTransport().send)
    threading.Thread(target=rapid.worker,name="rapid-delivery",daemon=True).start()
    LOG.info("RAPID_STARTED 1m_range=70 3bar_net=100 watchdog=45 standalone=false")
    return rapid
