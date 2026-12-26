import unittest
from lbank_restart import validate, missing
from lbank_native_candles import NativeCandleStore


def evidence(s):
    return [dict(host=h, server_ms=(s+61)*1000, received_ms=(s+62)*1000,
                 raw=dict(a='BTCUSDT', b='1m', c=s, k=s+60, d='100', f='102',
                          g='99', e='101', h='2', i='200'))
            for h in ('uuws.rerrkvifj.com','uuws.lbank.com')]


class Replay(unittest.TestCase):
    def test_rebuild(self):
        store = NativeCandleStore(':memory:', reconcile_closes=True)
        self.addCleanup(store.db.close)
        for s in (3000,3060,3180,3240,3120):
            ref = validate(evidence(s), missing(store,3400))
            bars = store.recover_reference_minute(ref,3400,archived=True)
            self.assertEqual(len(bars), int(s==3120))
        self.assertEqual(bars[0]['volume'],10)
        self.assertEqual(store.recover_reference_minute(ref,3500,archived=True),[])
        self.assertEqual(store.db.execute('select received from native_arrivals where start=3120').fetchone()[0],3400)
        self.assertNotIn(3300,missing(store,3367))

    def test_reject(self):
        for key,value in [('e','100'),('c',3060),('a','ETHUSDT'),('k',3059)]:
            pair=evidence(3000)
            pair[1]['raw'][key]=value
            self.assertIsNone(validate(pair,[3000,3060]))
        pair=evidence(3000)
        pair[0]['received_ms']+=4000
        self.assertIsNone(validate(pair,[3000]))
        self.assertIsNone(validate(pair[:1],[3000]))

    def test_independent(self):
        from lbank_restart import rebuild
        store=NativeCandleStore(':memory:',reconcile_closes=True)
        self.addCleanup(store.db.close)
        pairs=[evidence(s) for s in range(3000,3300,60)]
        five=evidence(3000)
        for x in five:
            x['raw'].update(b='5m',h='10',i='1000',k=3300)
            x.update(server_ms=3301000,received_ms=3302000)
        pairs.append(five)
        for x in pairs[0]:
            x['raw']['h']='2.001'
            x['raw']['i']='200.1'
        self.assertEqual(rebuild(store,3000,pairs,3400),'volume_mismatch')
        self.assertEqual(store.db.execute('select count(*) from native_bars').fetchone()[0],0)
        pairs[0]=evidence(3000)
        self.assertEqual(rebuild(store,3000,pairs,3400),'verified_replay')
        self.assertEqual(rebuild(store,3000,pairs,3400,True),'live_matched')
