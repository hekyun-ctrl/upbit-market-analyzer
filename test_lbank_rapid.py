import unittest
from lbank_rapid import Detector, Rapid

class RapidTest(unittest.TestCase):
    def setUp(self):
        self.d=Detector()

    def tick(self,t,p,o=45000,v=1):
        return self.d.feed(t//60*60,t,o,max(o,p),min(o,p),p,v)

    def test_levels(self):
        self.assertIsNone(self.tick(1,45069.9))
        self.assertIn('급등',self.tick(2,45070))
        self.assertIsNone(self.tick(3,45149))
        self.assertIn('강한 급변',self.tick(4,45150))
        self.assertIn('긴급',self.tick(5,45200))
        self.assertIsNone(self.tick(6,45250))
        self.assertIn('반전',self.tick(7,45150))
        self.assertIsNone(self.tick(8,45149))

    def test_drop_threshold(self):
        self.assertIsNone(self.tick(1,44930.1))
        self.assertIn("급락",self.tick(2,44930))

    def test_cross_minute(self):
        self.tick(59,45060)
        self.assertIn('급락',self.tick(61,44960,44990))

    def test_long_windows(self):
        events=[self.tick(i,45000-i*1.4,45000-(i//60*60)*1.4) for i in range(0,281,10)]
        self.assertEqual(sum(bool(m) for m in events),3)
        self.assertIn('연속 급변',events[18])
        self.assertIn('추세 가속',events[25])

    def test_wick(self):
        self.assertIn('고저폭',self.d.feed(0,2,45000,45035,44965,45000,1))
        self.assertIsNone(self.d.feed(0,3,45000,45060,44940,45000,1))

    def test_health(self):
        r=Rapid(None)
        self.assertIn('중단',r.health(r.seen+45))
        self.assertIsNone(r.health(r.seen+60))
        r.tick((60,60,45000,45000,44880,44880,1,0,61),100)
        self.assertTrue(r.out.empty())
        r.tick((60,60,45000,45000,44880,44880,1,0,61),62)
        self.assertIn('복구',r.health(r.seen))
        self.assertIn('급락',r.out.get_nowait()[1])

    def test_acceleration(self):
        self.tick(1,45000)
        self.tick(2,45020,v=2)
        self.assertIn('동반 가속',self.tick(3,45105,v=6))

    def test_deceleration_no_false_reversal(self):
        self.tick(1,45200)
        self.assertIsNone(self.tick(2,45120))
        self.assertIn('반전',self.tick(3,45100))
        self.assertIn('강한 급변',self.tick(4,45050))

    def test_replay_closes(self):
        # One-minute closes, 2026-12-16 01:25–01:35 KST.
        closes=[45185.1,45039.4,44945.1,44930.7,44925.3,44860.1,44828.2,44844.9,44802,44859.9,44840.7]
        events=[]
        for i,(a,b) in enumerate(zip(closes,closes[1:])):
            for offset in range(0,60,5):
                # Hold previous quote until next close, no invented extremes.
                msg=self.tick(i*60+offset,b if offset==55 else a,a)
                if msg:
                    events.append((i,msg))
        self.assertEqual(events[0][0],0)
        self.assertIn('급락',events[0][1])

    def test_native_frame(self):
        from lbank_native_candles import parse_bar
        r=Rapid(None)
        bar=parse_bar(dict(a='BTCUSDT',b='1m',c=120,d=45185.1,e=45039.4,
                           f=45185.1,g=45039.4,h=2,i=90000,k=166))
        r.tick(bar,167)
        self.assertIn('-145.7',r.out.get_nowait()[1])
