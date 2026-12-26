"""Safe Telegram transport diagnostics for the LBank notification monitor.

No bot tokens, chat IDs, message text, Telegram response bodies or URLs are
ever logged. Chat lookup tests credentials and access, NOT delivery of a real
message; delivery is only confirmed by successful sendMessage API response.
Ambiguous network timeouts are NOT immediately replayed to avoid duplicate
trade alerts. Existing caller-specific retries remain responsible for retries.
"""
import time
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request

LOG = logging.getLogger("lbank_telegram_transport")


ENTRY_ONLY = False


def enable_entry_only():
    global ENTRY_ONLY
    ENTRY_ONLY = True
    LOG.info("TELEGRAM_POLICY entry_only=true rapid=false rapid_context_seconds=180 health=false results=false")


def eligible_rapid(message):
    """Allow only the detector's labeled BTC risk notices."""
    if not isinstance(message, str):
        return False
    lines = message.splitlines()
    return (len(lines) in (3, 4)
            and lines[-1] == "시장 위험 알림 · 진입 신호 아님"
            and (len(lines) == 3 or lines[2] == "가격과 거래량 동반 가속")
            and lines[0].endswith(" 한국시간")
            and any(lines[0].startswith(f"[LBank BTCUSDT] {grade} | ")
                    for grade in ("급변", "강한 급변", "긴급", "연속 급변", "추세 가속"))
            and " USDT (" in lines[1] and " · 현재 " in lines[1])


_recent_rapid = None


def record_rapid(at, message):
    global _recent_rapid
    if eligible_rapid(message):
        header, detail = message.splitlines()[:2]
        _recent_rapid = at, header.partition(" | ")[2] + " · " + detail.partition(" · 현재 ")[0]


def entry_text(message):
    text = brief_entry(message)
    recent = _recent_rapid
    if recent and eligible_entry(message) and 0 <= time.monotonic() - recent[0] <= 180:
        return text + "\n최근 급변 · " + recent[1]
    return text


def eligible_entry(message):
    if not isinstance(message, str):
        return False
    lines = message.splitlines()
    if len(lines) < 3:
        return False
    header = lines[0]
    if header.startswith("[LBank BTCUSDT | "):
        return (lines[1].startswith("✅ 조건부 진입 검토 가능") and
                all(key in message for key in ("진입가:", "손절가:", "목표가1:")))
    turn = header.startswith(("[BTC 롱 | 조건부 · 저항 돌파 시 · 상위 추세 미확인]",
                              "[BTC 숏 | 조건부 · 지지 이탈 시 · 상위 추세 미확인]"))
    return ((turn or any(header.startswith(f"[BTC {side} | {status}]")
                for side in ("롱", "숏")
                for status in (("조건부 진입 · 지지 압축","조건부 진입 · 지지 이탈 초기") if side=="숏" else ()) + ("조건부 진입 · MACD 전환 초기","조건부 · 저항 돌파 시","조건부 · 지지 이탈 시","조건부 진입 · 단기 돌파 · 15분 중립", "진입 조건 충족", "단기 전환 조건 충족 · 상위 추세 역방향")))
            and all(key in message for key in ("진입가 검토 ", "손절가·무효 ", "목표가 1차 ")))


def brief_entry(message):
    """Render the validated BTC follow alert only. Preserve prices and expiry."""
    if not isinstance(message,str) or not message.startswith("[BTC "):
        return message
    lines=message.splitlines()
    if len(lines)<4 or not eligible_entry(message):
        return message
    header=lines[0].partition("]")[0][1:]
    expiry=lines[1].split(" · ")[-1]
    entry=lines[2].partition(" · ")[0]
    stop,sep,targets=lines[3].partition(" · 목표가 1차 ")
    if not (expiry.endswith("까지 유효") and entry.startswith("진입가 검토 ")
            and stop.startswith("손절가·무효 ") and sep):
        return message
    first,_,second=targets.partition(" / 2차 ")
    second,_,third=second.partition(" / 3차 ")
    target="🎯 1차 "+first
    if second and second!="미확인":
        target+=" · 2차 "+second
        if third and third!="미확인":
            target+=" · 3차 "+third
    return "\n".join([header+" · "+expiry.split("까지")[0]+" KST까지",
        entry.replace("진입가 검토 ","진입가 "),stop.replace("손절가·무효 ","🛑 손절가 "),
        target,"미도달 시 무효 · 추격 금지 · 자동주문 없음" if "조건부 · " in header else "범위 밖 추격 금지 · 자동주문 없음"])


def classify_telegram_status(code):
    return {
        400: "bad_request_or_invalid_chat",
        401: "bot_token_invalid",
        403: "chat_forbidden_or_bot_blocked",
        404: "api_endpoint_not_found",
        429: "telegram_rate_limited",
        500: "telegram_server_failure",
        502: "telegram_server_failure",
        503: "telegram_server_failure",
        504: "telegram_server_failure",
    }.get(code, "http_failure")


class TelegramTransport:
    def __init__(self, token=None, chat_id=None, opener=None):
        self.token = os.getenv("TELEGRAM_BOT_TOKEN", "") if token is None else token
        self.chat_id = os.getenv("TELEGRAM_CHAT_ID", "") if chat_id is None else chat_id
        self.opener = urllib.request.urlopen if opener is None else opener
        self.failures = 0
        self.last_class = None

    def _post(self, method, args=None, timeout=9):
        if not self.token:
            self.last_class = "missing_bot_token"
            self.failures += 1
            LOG.error("TELEGRAM_TRANSPORT_FAILURE method=%s class=%s",
                      method, self.last_class)
            return None
        encoded = {}
        for key, val in (args or {}).items():
            encoded[key] = json.dumps(val) if isinstance(val, (dict, list)) else str(val)
        payload = urllib.parse.urlencode(encoded).encode("utf-8")
        request = urllib.request.Request(
            "https://api.telegram.org/bot" + self.token + "/" + method,
            data=payload, method="POST")
        try:
            with self.opener(request, timeout=timeout) as reply:
                obj = json.load(reply)
            if isinstance(obj, dict) and obj.get("ok") is True:
                self.last_class = "success"
                return obj
            self.last_class = classify_telegram_status(
                obj.get("error_code") if isinstance(obj, dict) else None)
            self.failures += 1
            LOG.error("TELEGRAM_TRANSPORT_FAILURE method=%s class=%s",
                      method, self.last_class)
        except urllib.error.HTTPError as exc:
            self.last_class = classify_telegram_status(exc.code)
            self.failures += 1
            LOG.error("TELEGRAM_TRANSPORT_FAILURE method=%s http_status=%d class=%s",
                      method, exc.code, self.last_class)
        except (OSError, ValueError, TypeError, OverflowError) as exc:
            # URL errors can contain the token's URL. Log only exception type.
            self.last_class = "network_or_response_error"
            self.failures += 1
            LOG.warning("TELEGRAM_TRANSPORT_FAILURE method=%s class=%s exception=%s",
                        method, self.last_class, type(exc).__name__)
        return None

    def send(self, message, buttons=None):
        if eligible_rapid(message) or (ENTRY_ONLY and not eligible_entry(message)):
            self.last_class = "suppressed_by_policy"
            LOG.info("TELEGRAM_FILTER non_entry=true sent=false")
            return False
        if not self.chat_id:
            self.last_class = "missing_chat_id"
            self.failures += 1
            LOG.error("TELEGRAM_TRANSPORT_FAILURE method=sendMessage class=%s",
                      self.last_class)
            return False
        args = {"chat_id": self.chat_id, "text": entry_text(message)}
        if buttons is not None:
            args["reply_markup"] = {"inline_keyboard": buttons}
        return self._post("sendMessage", args) is not None

    def startup_probe_once(self, marker_path="/data/lbank_telegram_transport_probe_v1"):
        """Health-check and send ONE clearly labeled non-trade message.

        Reserve the marker with O_EXCL *before* sending, avoiding repeated pings
        during overlapping Railway deployments. Missing access is logged and
        does not interfere with the ongoing market monitor. Never sends orders.
        """
        token_ok, chat_ok = self.health()
        if not (token_ok and chat_ok):
            LOG.warning("TELEGRAM_STARTUP_PROBE_BLOCKED class=%s",
                        self.last_class or "chat_unavailable")
            return False
        directory = os.path.dirname(marker_path)
        try:
            if directory:
                os.makedirs(directory, exist_ok=True)
            fd = os.open(marker_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            LOG.info("TELEGRAM_STARTUP_PROBE_ALREADY_ATTEMPTED no_duplicate=true")
            return True
        except OSError as exc:
            LOG.warning("TELEGRAM_STARTUP_PROBE_MARKER_ERROR type=%s",
                        type(exc).__name__)
            return False
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as record:
                record.write("probe-reserved")
                record.flush()
                os.fsync(record.fileno())
            ok = self.send(
                "[LBank BTCUSDT | 통신 복구 검증]\n"
                "텔레그램 전송 경로의 시험 메시지입니다.\n"
                "진입 알람이나 매매 신호가 아닙니다. 자동주문 없음."
            )
            if ok:
                LOG.info("TELEGRAM_STARTUP_PROBE_DELIVERED telegram_api_ok=true "
                         "not_a_trade_alert=true")
                return True
            # After a definitively rejected call, a later restart can re-check.
            # Network ambiguity may deliver but miss acknowledgement; a retry
            # can duplicate only this non-trade diagnostic, never a trade alert.
            LOG.warning("TELEGRAM_STARTUP_PROBE_FAILED class=%s",
                        self.last_class)
            try:
                os.unlink(marker_path)
            except OSError:
                pass
            return False
        except OSError as exc:
            LOG.warning("TELEGRAM_STARTUP_PROBE_IO_ERROR type=%s",
                        type(exc).__name__)
            return False

    def health(self):
        """API-only credential/chat verification; no Telegram notification sent."""
        token_ok = self._post("getMe") is not None
        chat_ok = token_ok and bool(self.chat_id) and (
            self._post("getChat", {"chat_id": self.chat_id}) is not None)
        LOG.info("TELEGRAM_HEALTH api_token_ok=%s chat_access_ok=%s "
                 "not_a_delivery_test=true",
                 token_ok, chat_ok)
        return token_ok, chat_ok
