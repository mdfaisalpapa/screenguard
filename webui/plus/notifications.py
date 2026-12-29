"""Multi-channel notification sender + interactive Telegram bot (one-tap approvals)."""

import csv
import io
import json
import logging
import os
import threading
import time
import urllib.request

from . import blocklists, db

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

    def _tg_send_document(self, token: str, chat_id: str, filename: str, content: bytes, caption: str = ""):
        boundary = "----ScreenGuardPlusBoundary"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="caption"\r\n\r\n{caption}\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="document"; filename="{filename}"\r\n'
            f"Content-Type: text/csv\r\n\r\n"
        ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")
        try:
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/sendDocument",
                data=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20):
                return True
        except Exception as e:
            logger.warning("Telegram sendDocument failed: %s", e)
            return False

    def _pid_by_short(self, short_id: str) -> tuple[str | None, str]:
        for p in self.sg.profiles():
            pid = str(p.get("id", ""))
            if pid.startswith(short_id) or pid == short_id:
                return pid, (p.get("display_name") or p.get("name") or pid)
        return None, ""

    def _main_menu(self) -> tuple[str, dict]:
        profiles = self.sg.profiles()
        rows = []
        for p in profiles:
            pid = str(p.get("id", ""))
            short = pid[:8]
            name = p.get("display_name") or p.get("name") or pid
            st = self.sg.profile_status(pid) or {}
            icon = "🔒" if st.get("locked") else "🟢"
            rem = "unlimited" if st.get("unlimited") else f"{st.get('remaining_minutes', 0)}m"
            rows.append([{"text": f"{icon} {name} ({rem})", "callback_data": f"m:p:{short}"}])
        rows.append([
            {"text": "📊 Status", "callback_data": "m:status"},
            {"text": "⏳ Requests", "callback_data": "m:reqs"},
        ])
        rows.append([
            {"text": "🧾 Audit Log", "callback_data": "m:audit"},
            {"text": "📥 Export CSV", "callback_data": "m:csv"},
        ])
        return "*ScreenGuard Admin Panel*\nSelect a child or action:", {"inline_keyboard": rows}

    def _profile_menu(self, pid: str, name: str) -> tuple[str, dict]:
        short = pid[:8]
        st = self.sg.profile_status(pid) or {}
        bal = db.get_chore_balances().get(pid, 0)
        icon = "🔒 Locked" if st.get("locked") else "🟢 Active"
        rem = "unlimited" if st.get("unlimited") else f"{st.get('remaining_minutes', 0)}m left"
        used = st.get("used_minutes", 0)
        text = f"*{name}* — {icon}\nTime: {rem} ({used}m used)\nReward Bank: {bal}m"
        kb = {
            "inline_keyboard": [
                [
                    {"text": "+15m", "callback_data": f"pa:{short}:15"},
                    {"text": "+30m", "callback_data": f"pa:{short}:30"},
                    {"text": "-15m", "callback_data": f"pa:{short}:-15"},
                ],
                [
                    {"text": "🔒 Lock", "callback_data": f"pl:{short}:lock"},
                    {"text": "🔓 Unlock", "callback_data": f"pl:{short}:unlock"},
                    {"text": "🏖️ Pass 1h", "callback_data": f"pl:{short}:pass60"},
                ],
                [
                    {"text": "🎁 Chore Bank", "callback_data": f"m:cb:{short}"},
                    {"text": "🛡️ Blocklists", "callback_data": f"m:bl:{short}"},
                ],
                [
                    {"text": "📚 Focus Rules", "callback_data": f"m:fr:{short}"},
                    {"text": "⬅️ Back", "callback_data": "m:home"},
                ],
            ]
        }
        return text, kb

    def _chore_menu(self, pid: str, name: str) -> tuple[str, dict]:
        short = pid[:8]
        bal = db.get_chore_balances().get(pid, 0)
        text = f"*Chore / Reward Bank — {name}*\nCurrent balance: *{bal}m*"
        kb = {
            "inline_keyboard": [
                [
                    {"text": "+15m Bank", "callback_data": f"cb:{short}:15"},
                    {"text": "+30m Bank", "callback_data": f"cb:{short}:30"},
                ],
                [
                    {"text": "Redeem 15m", "callback_data": f"cr:{short}:15"},
                    {"text": "Redeem 30m", "callback_data": f"cr:{short}:30"},
                ],
                [{"text": "⬅️ Back", "callback_data": f"m:p:{short}"}],
            ]
        }
        return text, kb

    def _blocklist_menu(self, pid: str, name: str) -> tuple[str, dict]:
        short = pid[:8]
        rows = []
        for key, cat in blocklists.CATEGORIES.items():
            rows.append([
                {"text": f"⛔ Block {cat['label']}", "callback_data": f"bl:{short}:{key}:1"},
                {"text": "✅ Allow", "callback_data": f"bl:{short}:{key}:0"},
            ])
        rows.append([{"text": "⬅️ Back", "callback_data": f"m:p:{short}"}])
        return f"*Category Blocklists — {name}*", {"inline_keyboard": rows}

    def _focus_menu(self, pid: str, name: str) -> tuple[str, dict]:
        short = pid[:8]
        with db.connect() as conn:
            rules = [
                dict(r)
                for r in conn.execute("SELECT * FROM focus_rules WHERE profile_id = ? ORDER BY id DESC", (pid,)).fetchall()
            ]
        rows = []
        lines = [f"*Focus Rules — {name}*"]
        for r in rules:
            state = "ON" if r["enabled"] else "OFF"
            lines.append(f"• {r['name']} ({r['start_hhmm']}–{r['end_hhmm']}) — *{state}*")
            rows.append([{"text": f"Toggle {r['name']} ({state})", "callback_data": f"ft:{short}:{r['id']}"}])
        if not rules:
            lines.append("No rules configured yet (add them in `/plus`).")
        rows.append([{"text": "⬅️ Back", "callback_data": f"m:p:{short}"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _edit_menu(self, token: str, chat_id: str, msg_id: int | None, text: str, markup: dict | None = None):
        payload: dict = {"chat_id": chat_id, "text": text, "parse_mode": "Markdown"}
        if markup:
            payload["reply_markup"] = markup
        if msg_id:
            payload["message_id"] = msg_id
            self._tg_call(token, "editMessageText", payload)
        else:
            self._tg_call(token, "sendMessage", payload)

    def _build_csv_bytes(self) -> bytes:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT snap_date, profile_name, used_seconds, remaining_seconds, limit_seconds, is_locked "
                "FROM usage_snapshots ORDER BY snap_date DESC, profile_name"
            ).fetchall()
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["date", "profile", "used_min", "remaining_min", "limit_min", "locked"])
        for r in rows:
            w.writerow([r["snap_date"], r["profile_name"], r["used_seconds"] // 60, r["remaining_seconds"] // 60, r["limit_seconds"] // 60, bool(r["is_locked"])])
        return buf.getvalue().encode("utf-8")

    def _handle_callback(self, token: str, allowed_chats: set[str], cb: dict):
        chat_id = str(cb.get("message", {}).get("chat", {}).get("id", ""))
        if chat_id not in allowed_chats:
            return
        cb_id = cb.get("id")
        msg_id = cb.get("message", {}).get("message_id")
        data = cb.get("data", "")
        parts = data.split(":")
        toast = "Done"
        edit_pair: tuple[str, dict] | None = None

        # ── Navigation menus ──
        if data == "m:home":
            edit_pair = self._main_menu()
        elif data == "m:status":
            edit_pair = self._main_menu()
            toast = "Refreshed"
        elif data == "m:reqs":
            reqs = self.sg.time_requests()
            if not reqs:
                edit_pair = ("*Pending Time Requests*\nNone right now.", {"inline_keyboard": [[{"text": "⬅️ Back", "callback_data": "m:home"}]]})
            else:
                q = reqs[0]
                qid = str(q.get("id", ""))
                reason = q.get("reason") or "Extra time"
                mins = q.get("requested_minutes") or q.get("minutes") or "?"
                kb = time_request_buttons(qid)
                kb["inline_keyboard"].append([{"text": "⬅️ Back", "callback_data": "m:home"}])
                edit_pair = (f"*Time Request*\nRequested: {mins}m\nReason: {reason}", kb)
        elif data == "m:audit":
            with db.connect() as conn:
                rows = conn.execute("SELECT actor, action, target, details FROM audit_log ORDER BY id DESC LIMIT 10").fetchall()
            lines = ["*Recent Audit Log*"] + [f"• `{r['actor']}` {r['action']} {r['target']} {r['details']}" for r in rows]
            edit_pair = ("\n".join(lines) if rows else "*Audit Log*\nEmpty.", {"inline_keyboard": [[{"text": "⬅️ Back", "callback_data": "m:home"}]]})
        elif data == "m:csv":
            ok = self._tg_send_document(token, chat_id, "screenguard-usage.csv", self._build_csv_bytes(), "ScreenGuard usage export")
            toast = "CSV sent!" if ok else "Failed to send CSV"
        elif len(parts) == 3 and parts[0] == "m" and parts[1] == "p":
            pid, name = self._pid_by_short(parts[2])
            if pid:
                edit_pair = self._profile_menu(pid, name)
        elif len(parts) == 3 and parts[0] == "m" and parts[1] == "cb":
            pid, name = self._pid_by_short(parts[2])
            if pid:
                edit_pair = self._chore_menu(pid, name)
        elif len(parts) == 3 and parts[0] == "m" and parts[1] == "bl":
            pid, name = self._pid_by_short(parts[2])
            if pid:
                edit_pair = self._blocklist_menu(pid, name)
        elif len(parts) == 3 and parts[0] == "m" and parts[1] == "fr":
            pid, name = self._pid_by_short(parts[2])
            if pid:
                edit_pair = self._focus_menu(pid, name)
        # ── Profile quick actions ──
        elif len(parts) == 3 and parts[0] == "pa":
            pid, name = self._pid_by_short(parts[1])
            mins = int(parts[2])
            if pid:
                ok, info = self.sg.adjust_time(pid, mins, reason="Telegram menu")
                db.log_audit("telegram", "adjust_time", name, f"{mins:+d}m -> {info}")
                toast = f"{name}: {info}" if ok else f"Failed: {info}"
                edit_pair = self._profile_menu(pid, name)
        elif len(parts) == 3 and parts[0] == "pl":
            pid, name = self._pid_by_short(parts[1])
            act = parts[2]
            if pid:
                if act == "lock":
                    ok, info = self.sg.lock_now(pid)
                elif act == "unlock":
                    ok, info = self.sg.unlock(pid)
                else:
                    ok, info = self.sg.give_pass(pid, 60)
                db.log_audit("telegram", f"menu_{act}", name, info)
                toast = f"{name}: {info}" if ok else f"Failed: {info}"
                edit_pair = self._profile_menu(pid, name)
        elif len(parts) == 3 and parts[0] == "cb":
            pid, name = self._pid_by_short(parts[1])
            mins = int(parts[2])
            if pid:
                bal = db.adjust_chore_bank(pid, mins, "Telegram chore reward")
                db.log_audit("telegram", "chore_bank_add", name, f"+{mins}m -> {bal}m")
                toast = f"Added +{mins}m to bank ({bal}m)"
                edit_pair = self._chore_menu(pid, name)
        elif len(parts) == 3 and parts[0] == "cr":
            pid, name = self._pid_by_short(parts[1])
            mins = int(parts[2])
            if pid:
                bal = db.get_chore_balances().get(pid, 0)
                if mins > bal:
                    toast = f"Not enough bank balance ({bal}m)"
                else:
                    ok, info = self.sg.adjust_time(pid, mins, reason="Telegram chore redeem")
                    if ok:
                        new_bal = db.adjust_chore_bank(pid, -mins, "Redeemed via Telegram")
                        db.log_audit("telegram", "chore_redeem", name, f"-{mins}m -> {new_bal}m")
                        toast = f"Redeemed {mins}m ({new_bal}m left)"
                    else:
                        toast = f"Failed: {info}"
                edit_pair = self._chore_menu(pid, name)
        elif len(parts) == 4 and parts[0] == "bl":
            pid, name = self._pid_by_short(parts[1])
            cat = blocklists.CATEGORIES.get(parts[2])
            blocked = parts[3] == "1"
            if pid and cat:
                cnt = sum(1 for d in cat["domains"] if self.sg.set_domain_blocked(pid, d, blocked))
                db.log_audit("telegram", "blocklist_block" if blocked else "blocklist_allow", name, f"{cat['label']} ({cnt})")
                toast = f"{'Blocked' if blocked else 'Allowed'} {cnt} {cat['label']} sites"
                edit_pair = self._blocklist_menu(pid, name)
        elif len(parts) == 3 and parts[0] == "ft":
            pid, name = self._pid_by_short(parts[1])
            rid = int(parts[2])
            if pid:
                with db.connect() as conn:
                    row = conn.execute("SELECT enabled FROM focus_rules WHERE id = ?", (rid,)).fetchone()
                    if row:
                        new_val = 0 if row["enabled"] else 1
                        conn.execute("UPDATE focus_rules SET enabled = ? WHERE id = ?", (new_val, rid))
                        db.log_audit("telegram", "focus_toggle", str(rid), f"enabled={new_val}")
                        toast = f"Focus rule {'enabled' if new_val else 'disabled'}"
                edit_pair = self._focus_menu(pid, name)
        # ── Legacy alert buttons ──
        elif len(parts) == 4 and parts[0] == "tr":
            _, action, req_id, mins_s = parts
            mins = int(mins_s) if mins_s.isdigit() else 15
            ok, info = self.sg.decide_time_request(
                req_id, "add" if action == "add" else "decline", None if action == "decline" else mins
            )
            toast = f"{'Done' if ok else 'Failed'}: {info}"
            db.log_audit("telegram", f"time_request_{action}", req_id, f"{mins}m -> {toast}")
            if msg_id:
                old_text = cb.get("message", {}).get("text", "")
                self._tg_call(token, "editMessageText", {"chat_id": chat_id, "message_id": msg_id, "text": f"{old_text}\n\n✅ {toast}"})
        elif len(parts) == 3 and parts[0] == "adj":
            _, pid, mins_s = parts
            mins = int(mins_s)
            ok, info = self.sg.adjust_time(pid, mins, reason="Telegram quick button")
            toast = f"{'Done' if ok else 'Failed'}: {info}"
            db.log_audit("telegram", "adjust_time", pid, f"{mins:+d}m -> {toast}")
            if msg_id:
                old_text = cb.get("message", {}).get("text", "")
                self._tg_call(token, "editMessageText", {"chat_id": chat_id, "message_id": msg_id, "text": f"{old_text}\n\n✅ {toast}"})

        self._tg_call(token, "answerCallbackQuery", {"callback_query_id": cb_id, "text": toast[:180]})
        if edit_pair:
            self._edit_menu(token, chat_id, msg_id, edit_pair[0], edit_pair[1])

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
                "/menu — Open interactive Admin Panel\n"
                "/status — Show profile time remaining\n"
                "/add <name|id> <minutes> — Add/remove time\n"
                "/lock <name|id> — Lock session now\n"
                "/unlock <name|id> — Unlock session\n"
                "/pass <name|id> <minutes> — Grant temporary pass",
            )
        elif cmd == "/menu":
            text, kb = self._main_menu()
            self._edit_menu(token, chat_id, None, text, kb)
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
