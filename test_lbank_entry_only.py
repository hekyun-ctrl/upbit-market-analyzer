import unittest
from unittest.mock import patch
import lbank_telegram_transport as tg


class TestEntryOnly(unittest.TestCase):
    def test_outbound(self):
        client=tg.TelegramTransport(token="fake",chat_id="fake")
        with patch.object(tg,"ENTRY_ONLY",True), patch.object(client,"_post",return_value={}) as post:
            for msg in ("[LBank BTCUSDT] 급변", "[BTCUSDT] 초기 지지 이탈",
                        "[ZB BTCUSDT] 스윙 봉 감시 복구", "[BTCUSDT] 초기 경보 무효",
                        "[BTC 숏 | 03:11 KST 신호] 목표가 도달",
                        "[BTC 롱 | 진입 조건 충족]\n가격 없음\n",
                        "[LBank BTCUSDT | 롱]\n⛔ 진입 금지\n진입가: 손절가: 목표가1:"):
                self.assertFalse(client.send(msg))
            post.assert_not_called()
            for title in ("진입 조건 충족","단기 전환 조건 충족 · 상위 추세 역방향"):
                for side in ("롱","숏"):
                    self.assertTrue(client.send(f"[BTC {side} | {title}] 03:12 KST\n진입가 검토 1\n손절가·무효 2 · 목표가 1차 3"))
            self.assertTrue(client.send("[LBank BTCUSDT | 롱]\n✅ 조건부 진입 검토 가능 · 2단계 확인 통과\n진입가: 손절가: 목표가1:"))
            self.assertEqual(post.call_count,5)
