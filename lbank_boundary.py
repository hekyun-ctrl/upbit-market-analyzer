"""Early structure notice, independently of entry approval and target distance."""
import logging
import time

LOG=logging.getLogger("lbank_boundary")


class Boundary:
    def __init__(self):
        self.sent={}
        self.live=None
        self.last_log=0
        self.anchor=None

    def tick(self,t,p,snapshot):
        if self.live:
            at,d,level,target,buf=self.live
            failed=d*(p-level)<=-buf
            hit=target is not None and d*(p-target)>=0
            if failed or hit or t-at>=300 or t-self.last_log>=30:
                LOG.info("EARLY_ROOM at=%s elapsed=%s price=%s remaining=%s invalid=%s hit=%s",
                         at,t-at,p,None if target is None else round(d*(target-p),1),failed,hit)
                self.last_log=t
            if failed or hit or t-at>=300:
                self.live=None
                if failed:
                    return f"[BTCUSDT] 초기 경보 무효 · {level:,.1f} 재통과 · 현재 {p:,.1f} · 주문 신호 아님"
            else:
                return
        if snapshot is None:
            return
        minute,lo,hi,buf,levels,close=snapshot
        if not 0<=t-minute<75:
            return
        if self.anchor!=minute:
            self.anchor=minute
            LOG.info("EARLY_READY minute=%d low=%.1f high=%.1f",minute,lo,hi)
        d=1 if p>=hi+buf else -1 if p<=lo-buf else 0
        if not d or t-self.sent.get(d,-1000)<300:
            return
        level=hi if d>0 else lo
        if d*(p-close)<buf:
            return
        target=min((x for x in levels if d*(x-level)>0),key=lambda x:d*(x-level),default=None)
        self.sent[d]=self.last_log=t
        self.live=(t,d,level,target,buf)
        room=None if target is None else d*(target-p)
        LOG.info("EARLY_BREAK at=%s side=%s level=%s price=%s room=%s",t,d,level,p,room)
        room_text="다음 구간 미확인" if room is None else (
            f"다음 구간 {target:,.1f} · 남은 폭 {room:,.1f}달러" if room>0 else "첫 구간 이미 통과")
        kind="저항 돌파" if d>0 else "지지 이탈"
        stamp=time.strftime("%H:%M:%S",time.gmtime(t+32400))
        return (f"[BTCUSDT] 초기 {kind} · {stamp} 한국시간\n"
                f"직전 5개 1분봉 경계 {level:,.1f} → 현재 {p:,.1f}\n"
                f"{room_text}\n상위 추세·진입 조건 미확정 · 진입 신호 아님")
