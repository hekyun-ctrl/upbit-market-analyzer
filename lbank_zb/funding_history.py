"""Read-only official settled-rate archive. Rates alone do not certify funding PnL."""
import json
import logging
import os
import tempfile
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path

URL = 'https://openapi.lbank.com/api/v3/market/funding-history'
DOC = 'https://www.lbank.com/apidocs/api-reference/market-data/get-funding-rate-history/'
LOG = logging.getLogger('lbank_zb_funding')
DAY = 86400

def fetch_history(start, end, opener=None, clock=time.time):
    opener = opener or urllib.request.urlopen
    if not 0 <= start < end <= int(clock()) or end-start > 90*DAY:
        raise ValueError('FUNDING_RANGE')
    records = {}
    ids = set()
    total = None
    for page in range(1, 21):
        payload = {'symbol':'BTCUSDT','startTimeMs':start*1000,'endTimeMs':end*1000,
                   'pageIndex':page,'size':100}
        req = urllib.request.Request(URL, data=json.dumps(payload).encode(),
            headers={'Content-Type':'application/json','Accept':'application/json','User-Agent':'ZB-market-data/1.0',
                     'ex-timestamp':str(int(clock()*1000000000))}, method='POST')
        with opener(req, timeout=10) as response:
            raw = response.read(1000001)
        if len(raw)>1000000: raise ValueError('FUNDING_RESPONSE_SIZE')
        result=json.loads(raw)
        if str(result.get('code'))!='200': raise ValueError('FUNDING_API_REJECTED')
        data=result['data']
        if (data['symbol']!='BTCUSDT' or int(data['pageIndex'])!=page
                or int(data['startTimeMs'])!=start*1000 or int(data['endTimeMs'])!=end*1000):
            raise ValueError('FUNDING_QUERY_MISMATCH')
        reported=int(data['total'])
        if reported<0 or reported>2000 or (total is not None and total!=reported):
            raise ValueError('FUNDING_TOTAL_MISMATCH')
        total=reported
        rows=data['list']
        if not isinstance(rows,list) or len(rows)>100:
            raise ValueError('FUNDING_PAGE_SHAPE')
        for row in rows:
            stamp=int(row['fdRtTime'])
            rate=Decimal(str(row['capitalRate']))
            rid=str(row['id'])
            if (row['symbol']!='BTCUSDT' or not start*1000<=stamp<=end*1000
                    or stamp%1000 or not rate.is_finite() or abs(rate)>1
                    or not rid or stamp in records or rid in ids):
                raise ValueError('FUNDING_RECORD_INVALID')
            ids.add(rid)
            records[stamp]={'settlement_time_ms':stamp,'rate':str(rate),'id':rid,
                            'mark_price':None,'rate_source':URL}
        if len(records)==total:
            if not records: raise ValueError('FUNDING_HISTORY_EMPTY')
            return {'symbol':'BTCUSDT','start':start,'end':end,'received':int(clock()),
                    'pagination_complete':True,'rate_count':total,
                    'settlement_coverage_verified':False,'mark_price_verified':False,
                    'verified_funding_pnl':False,'source':URL,'documentation':DOC,
                    'records':[records[k] for k in sorted(records)]}
        if len(records)>total or not rows: raise ValueError('FUNDING_PAGE_INCOMPLETE')
    raise ValueError('FUNDING_PAGE_LIMIT')

def save_archive(path, archive):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.funding-',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(archive,f,sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

class FundingHistoryThread(threading.Thread):
    def __init__(self,path,fetcher=fetch_history):
        super().__init__(name='lbank-zb-funding-history',daemon=True)
        self.path=Path(path)
        self.fetcher=fetcher
        self.latest={'status':'NOT_FETCHED','rate_count':0,'verified_funding_pnl':False}
    def collect(self,now):
        # No request for a still-forming settlement or use of a displayed forecast.
        end=int(now)-60
        archive=self.fetcher(end-30*DAY,end)
        save_archive(self.path,archive)
        self.latest={k:v for k,v in archive.items() if k!='records'}
        self.latest['status']='RATES_ARCHIVED_MARK_PRICE_UNVERIFIED'
        return dict(self.latest)
    def run(self):
        while True:
            try:
                result=self.collect(time.time())
                LOG.info('ZB_FUNDING_HISTORY_STATUS %s',json.dumps(result,sort_keys=True))
            except Exception as exc:
                self.latest={**self.latest,'status':'FETCH_FAILED','last_error':type(exc).__name__}
                if isinstance(exc, urllib.error.HTTPError):
                    self.latest['http_status'] = exc.code
                    self.latest['retry_after'] = exc.headers.get('Retry-After')
                    exc.close()
                LOG.warning('ZB_FUNDING_HISTORY_FAILED type=%s http_status=%s verified_funding_pnl=false',
                            type(exc).__name__, getattr(exc, 'code', None))
            time.sleep(1800 if self.latest['status']!='FETCH_FAILED' else 300)
