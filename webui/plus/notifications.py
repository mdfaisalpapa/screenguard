"""Multi-channel notification sender + interactive Telegram bot (one-tap approvals)."""

import json
import logging
import os
import threading
import time
import urllib.request

from . import db

logger = logging.getLogger(__name__)


def _cfg(key: str, env_key: str) -> str:
    return (db.get_setting(key, "") or os.environ.get(env_key, "")).strip()


def _chat_ids() -> list[str]:
    raw = _cfg("tg_chat_id", "TG_CHAT_ID")
    return [c.strip() for c in raw.split(",") if c.strip()]


def send_telegram(title: str, message: str, reply_markup: dict | None = None, chat_ids: list[str] | None = None) -> tuple[bool, str]:
    token = _cfg("tg_bot_token", "TG_BOT_TOKEN")
    targets = chat_ids if chat_ids is not None else _chat_ids()
    if not token or not targets:
        return False, "Telegram not configured"
    sent = 0
    last_err = ""
    for chat_id in targets:
        payload: dict = {
            "chat_id": chat_id,
            "text": f"*{title}*\n{message}",
            "parse_mode": "Markdown",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                if resp.status == 200:
                    sent += 1
        except Exception as e:
            last_err = str(e)
            logger.warning("Telegram send error for chat %s: %s", chat_id, e)
    if sent > 0:
        return True, f"Telegram sent ({sent}/{len(targets)})"
    return False, last_err or "Telegram send failed"


def send_ntfy(title: str, message: str) -> tuple[bool, str]:
    url = _cfg("ntfy_url", "NTFY_URL")
    if not url:
        return False, "ntfy not configured"
    try:
        req = urllib.request.Request(
            url,
            data=message.encode("utf-8"),
            headers={"Title": title},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=6):
            return True, "ntfy sent"
    except Exception as e:
        logger.warning("ntfy send error: %s", e)
        return False, str(e)


def send_discord(title: str, message: str) -> tuple[bool, str]:
    url = _cfg("discord_webhook_url", "DISCORD_WEBHOOK_URL")
    if not url:
        return False, "Discord not configured"
    payload = {"embeds": [{"title": title, "description": message, "color": 5814783}]}
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "ScreenGuardPlus/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=6):
            return True, "Discord sent"
    except Exception as e:
        logger.warning("Discord send error: %s", e)
        return False, str(e)


def send_gotify(title: str, message: str) -> tuple[bool, str]:
    base = _cfg("gotify_url", "GOTIFY_URL").rstrip("/")
    token = _cfg("gotify_token", "GOTIFY_TOKEN")
    if not base or not token:
        return False, "Gotify not configured"
    payload = {"title": title, "message": message, "priority": 5}
    try:
        req = urllib.request.Request(
            f"{base}/message?token={token}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=6):
            return True, "Gotify sent"
    except Exception as e:
        logger.warning("Gotify send error: %s", e)
        return False, str(e)


def notify_all(title: str, message: str, tg_buttons: dict | None = None) -> dict:
    """Broadcast to all configured notification channels."""
    results = {}
    for name, fn in (
        ("telegram", lambda: send_telegram(title, message, tg_buttons)),
        ("ntfy", lambda: send_ntfy(title, message)),
        ("discord", lambda: send_discord(title, message)),
        ("gotify", lambda: send_gotify(title, message)),
    ):
        ok, info = fn()
        if ok or "not configured" not in info:
            results[name] = {"ok": ok, "info": info}
    return results


def time_request_buttons(request_id: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "+15m", "callback_data": f"tr:add:{request_id}:15"},
                {"text": "+30m", "callback_data": f"tr:add:{request_id}:30"},
                {"text": "Decline", "callback_data": f"tr:decline:{request_id}:0"},
            ]
        ]
    }


class TelegramBotPoller:
    """Lightweight long-polling bot using only stdlib urllib."""

    def __init__(self, sg_client):
        self.sg = sg_client
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="sgp-telegram-bot", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _tg_call(self, token: str, method: str, payload: dict) -> dict | None:
        try:
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/{method}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            logger.debug("Telegram API %s failed: %s", method, e)
            return None

    def _run(self):
        offset = int(db.get_state("tg_offset", 0) or 0)
        while not self._stop.is_set():
            token = _cfg("tg_bot_token", "TG_BOT_TOKEN")
            allowed_chats = set(_chat_ids())
            if not token or not allowed_chats:
                self._stop.wait(10)
                continue

            data = self._tg_call(token, "getUpdates", {"offset": offset, "timeout": 20})
            if not data or not data.get("ok"):
                self._stop.wait(5)
                continue

            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                db.set_state("tg_offset", offset)
                try:
                    if "callback_query" in upd:
                        self._handle_callback(token, allowed_chats, upd["callback_query"])
                    elif "message" in upd:
                        self._handle_message(token, allowed_chats, upd["message"])
                except Exception as e:
                    logger.warning("Telegram update error: %s", e)

    def _handle_callback(self, token: str, allowed_chats: set[str], cb: dict):
        chat_id = str(cb.get("message", {}).get("chat", {}).get("id", ""))
        if chat_id not in allowed_chats:
            return
        cb_id = cb.get("id")
        data = cb.get("data", "")
        parts = data.split(":")
        reply = "Unknown action"
        if len(parts) == 4 and parts[0] == "tr":
            _, action, req_id, mins_s = parts
            mins = int(mins_s) if mins_s.isdigit() else 15
            ok, info = self.sg.decide_time_request(
                req_id, "add" if action == "add" else "decline", None if action == "decline" else mins
            )
            reply = f"{'Done' if ok else 'Failed'}: {info}"
            db.log_audit("telegram", f"time_request_{action}", req_id, f"{mins}m -> {reply}")
        elif len(parts) == 3 and parts[0] == "adj":
            _, pid, mins_s = parts
            mins = int(mins_s)
            ok, info = self.sg.adjust_time(pid, mins, reason="Telegram quick button")
            reply = f"{'Done' if ok else 'Failed'}: {info}"
            db.log_audit("telegram", "adjust_time", pid, f"{mins:+d}m -> {reply}")

        self._tg_call(token, "answerCallbackQuery", {"callback_query_id": cb_id, "text": reply[:180]})
        msg_id = cb.get("message", {}).get("message_id")
        if msg_id:
            old_text = cb.get("message", {}).get("text", "")
            self._tg_call(
                token,
                "editMessageText",
                {"chat_id": chat_id, "message_id": msg_id, "text": f"{old_text}\n\n✅ {reply}"},
            )

    def _resolve_profile(self, query: str) -> tuple[str | None, str]:
        """Resolve a profile UUID or display name (case-insensitive) to (id, name)."""
        q = query.strip().lower()
        profiles = self.sg.profiles()
        # 1. Exact ID or exact name match
        for p in profiles:
            pid = str(p.get("id", ""))
            name = p.get("display_name") or p.get("name") or pid
            if pid.lower() == q or name.lower() == q:
                return pid, name
        # 2. Prefix / substring match on name
        matches = [
            (str(p.get("id", "")), p.get("display_name") or p.get("name") or str(p.get("id", "")))
            for p in profiles
            if q in (p.get("display_name") or p.get("name") or "").lower()
        ]
        if len(matches) == 1:
            return matches[0]
        return None, ""

    def _handle_message(self, token: str, allowed_chats: set[str], msg: dict):
        chat_id = str(msg.get("chat", {}).get("id", ""))
        if chat_id not in allowed_chats:
            return
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            return
        parts = text.split()
        cmd = parts[0].lower().split("@")[0]

        if cmd in ("/start", "/help"):
            send_telegram(
                "ScreenGuard Plus Bot",
                "/status — Show profile time remaining\n"
                "/add <name|id> <minutes> — Add/remove time\n"
                "/lock <name|id> — Lock session now\n"
                "/unlock <name|id> — Unlock session\n"
                "/pass <name|id> <minutes> — Grant temporary pass",
            )
        elif cmd == "/status":
            profiles = self.sg.profiles()
            if not profiles:
                send_telegram("Status", "No profiles found or ScreenGuard API unreachable.")
                return
            lines = []
            for p in profiles:
                pid = str(p.get("id"))
                name = p.get("display_name") or p.get("name") or pid
                st = self.sg.profile_status(pid) or {}
                rem = int(st.get("remaining_minutes", 0) or 0)
                used = int(st.get("used_minutes", 0) or 0)
                locked = "🔒" if st.get("locked") else "🟢"
                if st.get("unlimited"):
                    lines.append(f"{locked} *{name}*: unlimited ({used}m used)")
                else:
                    lines.append(f"{locked} *{name}*: {rem}m left ({used}m used)")
            send_telegram("ScreenGuard Status", "\n".join(lines))
        elif cmd == "/add" and len(parts) >= 3:
            pid, pname = self._resolve_profile(parts[1])
            if not pid:
                send_telegram("Adjust Time", f"❌ Profile not found: `{parts[1]}`")
                return
            mins = int(parts[2])
            ok, info = self.sg.adjust_time(pid, mins, reason="Telegram /add")
            db.log_audit("telegram", "adjust_time", pname, f"{mins:+d}m -> {info}")
            send_telegram("Adjust Time", f"{'✅' if ok else '❌'} {pname}: {info}")
        elif cmd == "/lock" and len(parts) >= 2:
            pid, pname = self._resolve_profile(parts[1])
            if not pid:
                send_telegram("Lock", f"❌ Profile not found: `{parts[1]}`")
                return
            ok, info = self.sg.lock_now(pid)
            db.log_audit("telegram", "lock_now", pname, info)
            send_telegram("Lock", f"{'✅' if ok else '❌'} {pname}: {info}")
        elif cmd == "/unlock" and len(parts) >= 2:
            pid, pname = self._resolve_profile(parts[1])
            if not pid:
                send_telegram("Unlock", f"❌ Profile not found: `{parts[1]}`")
                return
            ok, info = self.sg.unlock(pid)
            db.log_audit("telegram", "unlock", pname, info)
            send_telegram("Unlock", f"{'✅' if ok else '❌'} {pname}: {info}")
        elif cmd == "/pass" and len(parts) >= 3:
            pid, pname = self._resolve_profile(parts[1])
            if not pid:
                send_telegram("Temporary Pass", f"❌ Profile not found: `{parts[1]}`")
                return
            mins = int(parts[2])
            ok, info = self.sg.give_pass(pid, mins)
            db.log_audit("telegram", "give_pass", pname, f"{mins}m -> {info}")
            send_telegram("Temporary Pass", f"{'✅' if ok else '❌'} {pname}: {info}")
        else:
            send_telegram("Usage", "Send /help for available commands.")
