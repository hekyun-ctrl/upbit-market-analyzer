import unittest
from unittest.mock import patch
import lbank_telegram_transport as tg

class Brief(unittest.TestCase):
    def test_wire_text(self):
        for side,title,second in [('숏','진입 조건 충족','40,881.5'),('롱','단기 전환 조건 충족 · 상위 추세 역방향','미확인'),('숏','조건부 진입 · 지지 압축','미확인')]:
            message=(f"[BTC {side} | {title}] 23:18:03 KST\n우주심님 · LBank BTCUSDT · 23:19:03까지 유효\n"
                     "진입가 검토 43,612.2~43,638.3 · 60초 유효\n"
                     f"손절가·무효 43,780.6 · 목표가 1차 41,830.1 / 2차 {second}\nRSI MACD")
            client=tg.TelegramTransport(token='fake',chat_id='fake')
            with patch.object(tg,'ENTRY_ONLY',True),patch.object(client,'_post',return_value={}) as post:
                self.assertTrue(client.send(message))
                body=post.call_args.args[1]["text"]
                self.assertEqual(len(body.splitlines()),5)
                for value in (side,title,"23:19:03","43,612.2~43,638.3","43,780.6","41,830.1","추격 금지","자동주문 없음"):
                    self.assertIn(value,body)
                self.assertEqual("2차" in body,second!="미확인")
                self.assertNotIn("RSI",body)
                if second!="미확인": self.assertIn(second,body)
