"""Multi-channel notification sender + interactive Telegram bot (one-tap approvals)."""

import csv
import io
import json
import logging
import os
import threading
import time
import urllib.request

from . import blocklists, db, integrations

SAFESEARCH_SENTINEL = "safesearch.screenguard.local"
YOUTUBE_STRICT_SENTINEL = "youtube-strict.screenguard.local"
PRESET_MESSAGES = [
    ("din", "Dinner in 5 minutes!"),
    ("sav", "Please save your work soon."),
    ("bed", "Time to wrap up for bed."),
    ("hwk", "Time for homework now."),
]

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
            {"text": "📈 7-Day Report", "callback_data": "m:week"},
        ])
        rows.append([
            {"text": "⏳ Requests", "callback_data": "m:reqs"},
            {"text": "🆕 App Approvals", "callback_data": "m:appsreq"},
        ])
        rows.append([
            {"text": "💻 Devices", "callback_data": "m:agents"},
            {"text": "⚙️ Settings", "callback_data": "m:cfg"},
        ])
        rows.append([
            {"text": "🧾 Audit Log", "callback_data": "m:audit"},
            {"text": "🌐 Web Log", "callback_data": "m:weblog"},
        ])
        rows.append([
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
                    {"text": "🏖️ Pass...", "callback_data": f"m:pass:{short}"},
                ],
                [
                    {"text": "🎮 Apps & Limits", "callback_data": f"m:ag:{short}"},
                    {"text": "💬 Send Msg", "callback_data": f"m:msg:{short}"},
                ],
                [
                    {"text": "🎁 Chore Bank", "callback_data": f"m:cb:{short}"},
                    {"text": "🛡️ Blocklists", "callback_data": f"m:bl:{short}"},
                ],
                [
                    {"text": "📚 Focus Rules", "callback_data": f"m:fr:{short}"},
                    {"text": "📅 Daily Limit", "callback_data": f"m:dl:{short}"},
                ],
                [
                    {"text": "🔄 Sync AdGuard", "callback_data": f"adg:{short}"},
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
        rows.append([
            {"text": "🔎 SafeSearch ON", "callback_data": f"ss:{short}:s:1"},
            {"text": "OFF", "callback_data": f"ss:{short}:s:0"},
        ])
        rows.append([
            {"text": "▶️ YT Strict ON", "callback_data": f"ss:{short}:y:1"},
            {"text": "OFF", "callback_data": f"ss:{short}:y:0"},
        ])
        rows.append([{"text": "⬅️ Back", "callback_data": f"m:p:{short}"}])
        return f"*Category Blocklists & SafeSearch — {name}*", {"inline_keyboard": rows}

    def _pass_menu(self, pid: str, name: str) -> tuple[str, dict]:
        short = pid[:8]
        kb = {
            "inline_keyboard": [
                [
                    {"text": "30m", "callback_data": f"ps:{short}:30"},
                    {"text": "1h", "callback_data": f"ps:{short}:60"},
                    {"text": "2h", "callback_data": f"ps:{short}:120"},
                    {"text": "4h", "callback_data": f"ps:{short}:240"},
                ],
                [{"text": "End Active Pass", "callback_data": f"ps:{short}:0"}],
                [{"text": "⬅️ Back", "callback_data": f"m:p:{short}"}],
            ]
        }
        return f"*Vacation / Temp Pass — {name}*\nChoose duration:", kb

    def _msg_menu(self, pid: str, name: str) -> tuple[str, dict]:
        short = pid[:8]
        rows = [[{"text": label, "callback_data": f"sm:{short}:{code}"}] for code, label in PRESET_MESSAGES]
        rows.append([{"text": "⬅️ Back", "callback_data": f"m:p:{short}"}])
        return f"*Send Desktop Message — {name}*", {"inline_keyboard": rows}

    def _daily_limit_menu(self, pid: str, name: str) -> tuple[str, dict]:
        short = pid[:8]
        day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        current = {int(l["day_of_week"]): int(l["allowed_minutes"]) for l in self.sg.get_daily_limits(pid) if "day_of_week" in l and l.get("allowed_minutes") is not None}
        summary = ", ".join(
            f"{day_names[d]}: {current[d]}m" if d in current else f"{day_names[d]}: ∞"
            for d in range(7)
        )
        text = f"*Daily Limits — {name}*\n{summary}\n\nSet *All Days* (or *Weekdays* / *Weekend*):"
        kb = {
            "inline_keyboard": [
                [
                    {"text": "All: 30m", "callback_data": f"dl:{short}:a:30"},
                    {"text": "All: 1h", "callback_data": f"dl:{short}:a:60"},
                    {"text": "All: 2h", "callback_data": f"dl:{short}:a:120"},
                ],
                [
                    {"text": "All: 3h", "callback_data": f"dl:{short}:a:180"},
                    {"text": "All: ∞", "callback_data": f"dl:{short}:a:-1"},
                    {"text": "All: Block", "callback_data": f"dl:{short}:a:0"},
                ],
                [
                    {"text": "Wkday: 1h", "callback_data": f"dl:{short}:w:60"},
                    {"text": "Wkday: 2h", "callback_data": f"dl:{short}:w:120"},
                    {"text": "Wkend: 3h", "callback_data": f"dl:{short}:e:180"},
                ],
                [{"text": "⬅️ Back", "callback_data": f"m:p:{short}"}],
            ]
        }
        return text, kb

    def _app_groups_menu(self, pid: str, name: str) -> tuple[str, dict]:
        short = pid[:8]
        board = self.sg.get_app_board(pid)
        groups = board.get("groups", []) if isinstance(board, dict) else []
        lines = [f"*Apps & Group Limits — {name}*"]
        rows = []
        for g in groups[:8]:
            gid = str(g.get("id", ""))
            gshort = gid[:8]
            gname = g.get("name") or g.get("builtin") or gshort
            used = int(g.get("used_today_minutes", 0) or 0)
            lines.append(f"• {gname}: {used}m used today")
            if gid:
                rows.append([
                    {"text": f"{gname} +15m", "callback_data": f"ag:{short}:{gshort}:15"},
                    {"text": "-15m", "callback_data": f"ag:{short}:{gshort}:-15"},
                ])
        if not groups:
            lines.append("No app groups reported yet.")
        rows.append([{"text": "⬅️ Back", "callback_data": f"m:p:{short}"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _agents_menu(self) -> tuple[str, dict]:
        agents = self.sg.agents()
        lines = ["*Managed Devices*"]
        rows = []
        for a in agents[:8]:
            aid = str(a.get("id", ""))
            name = a.get("display_name") or a.get("hostname") or aid[:8]
            online = bool(a.get("online", a.get("connected", False)))
            ver = a.get("version") or a.get("agent_version") or ""
            lines.append(f"{'🟢' if online else '🔴'} *{name}* {ver}".strip())
            if aid:
                rows.append([{"text": f"⬆️ Update {name}", "callback_data": f"au:{aid[:8]}"}])
        if not agents:
            lines.append("No agents paired.")
        rows.append([{"text": "⬅️ Back", "callback_data": "m:home"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _settings_menu(self) -> tuple[str, dict]:
        rollover = db.get_setting("rollover_enabled", "0") == "1"
        offline = db.get_setting("agent_offline_alert", "1") == "1"
        low = db.get_setting("low_time_alert_minutes", "10")
        text = (
            "*Plus Settings*\n"
            f"• Daily Rollover: *{'ON' if rollover else 'OFF'}*\n"
            f"• Agent Offline Alert: *{'ON' if offline else 'OFF'}*\n"
            f"• Low-Time Alert: *{low}m*"
        )
        kb = {
            "inline_keyboard": [
                [
                    {"text": f"Rollover: {'ON' if rollover else 'OFF'}", "callback_data": "cf:roll"},
                    {"text": f"Offline Alert: {'ON' if offline else 'OFF'}", "callback_data": "cf:off"},
                ],
                [
                    {"text": "Low: 5m", "callback_data": "cf:low:5"},
                    {"text": "Low: 10m", "callback_data": "cf:low:10"},
                    {"text": "Low: 15m", "callback_data": "cf:low:15"},
                ],
                [{"text": "🧪 Send Test Alert", "callback_data": "cf:test"}],
                [{"text": "⬅️ Back", "callback_data": "m:home"}],
            ]
        }
        return text, kb

    def _week_report_menu(self) -> tuple[str, dict]:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT profile_name, SUM(used_seconds) AS total_s, COUNT(*) AS days "
                "FROM usage_snapshots "
                "WHERE snap_date >= date('now', '-6 days') "
                "GROUP BY profile_name ORDER BY profile_name"
            ).fetchall()
        lines = ["*7-Day Screen Time Summary*"]
        for r in rows:
            mins = int(r["total_s"] or 0) // 60
            lines.append(f"• *{r['profile_name']}*: {mins // 60}h {mins % 60}m ({r['days']} day(s))")
        if not rows:
            lines.append("No usage snapshots recorded yet.")
        return "\n".join(lines), {"inline_keyboard": [[{"text": "⬅️ Back", "callback_data": "m:home"}]]}

    def _web_log_menu(self) -> tuple[str, dict]:
        log_path = os.environ.get("SG_DNS_LOG_PATH", "/var/lib/screenguard/dns-queries.jsonl")
        kb = {"inline_keyboard": [[{"text": "🔄 Refresh", "callback_data": "m:weblog"}, {"text": "⬅️ Back", "callback_data": "m:home"}]]}
        if not os.path.exists(log_path):
            return (
                "*Recent Websites (DNS Log)*\n"
                "No log file yet. Enable `dns_query_log = true` in `/etc/screenguard/agent.toml` "
                "and restart `screenguard-agent` (with fork binary deployed).",
                kb,
            )
        seen: list[str] = []
        seen_set: set[str] = set()
        try:
            with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()[-400:]
            for line in reversed(lines):
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                dom = str(entry.get("domain", "")).strip()
                blk = bool(entry.get("blocked"))
                uid = entry.get("uid", "")
                key = f"{uid}:{dom}:{blk}"
                if not dom or key in seen_set:
                    continue
                seen_set.add(key)
                icon = "⛔" if blk else "🟢"
                seen.append(f"{icon} `{dom}` (uid {uid})")
                if len(seen) >= 25:
                    break
        except OSError as e:
            return f"*Recent Websites (DNS Log)*\nRead error: {e}", kb
        if not seen:
            return "*Recent Websites (DNS Log)*\nNo DNS queries recorded yet.", kb
        return "*Recent Websites (DNS Log)*\n" + "\n".join(seen), kb

    def _app_approvals_menu(self) -> tuple[str, dict]:
        reqs = self.sg.app_requests()
        if not reqs:
            return "*Pending App Approvals*\nNone right now.", {"inline_keyboard": [[{"text": "⬅️ Back", "callback_data": "m:home"}]]}
        q = reqs[0]
        pid = str(q.get("profile_id", ""))
        app_id = str(q.get("app_id", ""))
        app_name = q.get("app_name") or q.get("name") or app_id
        short = pid[:8]
        kb = {
            "inline_keyboard": [
                [
                    {"text": "✅ Allow", "callback_data": f"ap:{short}:a:{app_id[:20]}"},
                    {"text": "⛔ Keep Blocked", "callback_data": f"ap:{short}:b:{app_id[:20]}"},
                ],
                [{"text": "⬅️ Back", "callback_data": "m:home"}],
            ]
        }
        return f"*App Approval Request*\nApp: *{app_name}*\nProfile: `{short}`", kb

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
        elif data == "m:week":
            edit_pair = self._week_report_menu()
        elif data == "m:agents":
            edit_pair = self._agents_menu()
        elif data == "m:cfg":
            edit_pair = self._settings_menu()
        elif data == "m:appsreq":
            edit_pair = self._app_approvals_menu()
        elif data == "m:weblog":
            edit_pair = self._web_log_menu()
        elif data == "m:csv":
            ok = self._tg_send_document(token, chat_id, "screenguard-usage.csv", self._build_csv_bytes(), "ScreenGuard usage export")
            toast = "CSV sent!" if ok else "Failed to send CSV"
        elif len(parts) == 3 and parts[0] == "m" and parts[1] == "pass":
            pid, name = self._pid_by_short(parts[2])
            if pid:
                edit_pair = self._pass_menu(pid, name)
        elif len(parts) == 3 and parts[0] == "m" and parts[1] == "msg":
            pid, name = self._pid_by_short(parts[2])
            if pid:
                edit_pair = self._msg_menu(pid, name)
        elif len(parts) == 3 and parts[0] == "m" and parts[1] == "ag":
            pid, name = self._pid_by_short(parts[2])
            if pid:
                edit_pair = self._app_groups_menu(pid, name)
        elif len(parts) == 3 and parts[0] == "m" and parts[1] == "dl":
            pid, name = self._pid_by_short(parts[2])
            if pid:
                edit_pair = self._daily_limit_menu(pid, name)
        elif len(parts) == 4 and parts[0] == "dl":
            pid, name = self._pid_by_short(parts[1])
            scope, mins = parts[2], int(parts[3])
            if pid:
                current = {
                    int(l["day_of_week"]): int(l["allowed_minutes"])
                    for l in self.sg.get_daily_limits(pid)
                    if "day_of_week" in l and l.get("allowed_minutes") is not None
                }
                days = list(range(7)) if scope == "a" else ([0, 1, 2, 3, 4] if scope == "w" else [5, 6])
                for d in days:
                    if mins < 0:
                        current.pop(d, None)
                    else:
                        current[d] = mins
                payload = [{"day_of_week": d, "allowed_minutes": m} for d, m in sorted(current.items())]
                ok, info = self.sg.set_daily_limits(pid, payload)
                label = "unlimited" if mins < 0 else f"{mins}m"
                db.log_audit("telegram", "daily_limits", name, f"{scope}={label} -> {info}")
                toast = f"{name}: set {label}" if ok else f"Failed: {info}"
                edit_pair = self._daily_limit_menu(pid, name)
        elif len(parts) == 3 and parts[0] == "ps":
            pid, name = self._pid_by_short(parts[1])
            mins = int(parts[2])
            if pid:
                ok, info = self.sg.end_pass(pid) if mins == 0 else self.sg.give_pass(pid, mins)
                db.log_audit("telegram", "pass", name, f"{mins}m -> {info}")
                toast = f"{name}: {info}" if ok else f"Failed: {info}"
                edit_pair = self._profile_menu(pid, name)
        elif len(parts) == 3 and parts[0] == "sm":
            pid, name = self._pid_by_short(parts[1])
            text_map = dict(PRESET_MESSAGES)
            msg_body = text_map.get(parts[2])
            if pid and msg_body:
                ok, info = self.sg.notify_profile(pid, msg_body)
                db.log_audit("telegram", "notify", name, msg_body)
                toast = f"Sent to {name}" if ok else f"Failed: {info}"
                edit_pair = self._profile_menu(pid, name)
        elif len(parts) == 4 and parts[0] == "ag":
            pid, name = self._pid_by_short(parts[1])
            gshort, mins = parts[2], int(parts[3])
            if pid:
                groups = (self.sg.get_app_board(pid) or {}).get("groups", [])
                gid = next((str(g.get("id")) for g in groups if str(g.get("id", "")).startswith(gshort)), None)
                if gid:
                    ok, info = self.sg.adjust_app_group(pid, gid, mins)
                    db.log_audit("telegram", "app_group_adjust", name, f"{mins:+d}m -> {info}")
                    toast = info if ok else f"Failed: {info}"
                edit_pair = self._app_groups_menu(pid, name)
        elif len(parts) == 4 and parts[0] == "ss":
            pid, name = self._pid_by_short(parts[1])
            sentinel = SAFESEARCH_SENTINEL if parts[2] == "s" else YOUTUBE_STRICT_SENTINEL
            on = parts[3] == "1"
            if pid:
                ok = self.sg.set_domain_blocked(pid, sentinel, on) if on else self.sg.delete_domain(pid, sentinel)
                db.log_audit("telegram", "safesearch", name, f"{sentinel}={'on' if on else 'off'}")
                toast = f"{'Enabled' if on else 'Disabled'} {sentinel}" if ok else "Failed"
                edit_pair = self._blocklist_menu(pid, name)
        elif len(parts) == 2 and parts[0] == "adg":
            pid, name = self._pid_by_short(parts[1])
            if pid:
                domains = [d.get("domain", "") for d in self.sg.get_blocked_domains(pid) if d.get("enabled", True)]
                ok, info = integrations.sync_adguard_blocked_domains(pid, domains)
                db.log_audit("telegram", "adguard_sync", name, info)
                toast = info
                edit_pair = self._profile_menu(pid, name)
        elif len(parts) == 2 and parts[0] == "au":
            aid = next((str(a.get("id")) for a in self.sg.agents() if str(a.get("id", "")).startswith(parts[1])), None)
            if aid:
                ok, info = self.sg.trigger_agent_update(aid)
                db.log_audit("telegram", "agent_update", aid[:8], info)
                toast = info if ok else f"Failed: {info}"
            edit_pair = self._agents_menu()
        elif parts[0] == "cf":
            if len(parts) == 2 and parts[1] == "roll":
                nv = "0" if db.get_setting("rollover_enabled", "0") == "1" else "1"
                db.set_setting("rollover_enabled", nv)
                toast = f"Rollover {'ON' if nv == '1' else 'OFF'}"
            elif len(parts) == 2 and parts[1] == "off":
                nv = "0" if db.get_setting("agent_offline_alert", "1") == "1" else "1"
                db.set_setting("agent_offline_alert", nv)
                toast = f"Offline alert {'ON' if nv == '1' else 'OFF'}"
            elif len(parts) == 3 and parts[1] == "low":
                db.set_setting("low_time_alert_minutes", parts[2])
                toast = f"Low-time alert set to {parts[2]}m"
            elif len(parts) == 2 and parts[1] == "test":
                notify_all("ScreenGuard Plus Test", "Test alert from Telegram Settings menu!")
                toast = "Test alert sent!"
            edit_pair = self._settings_menu()
        elif len(parts) == 4 and parts[0] == "ap":
            pid, name = self._pid_by_short(parts[1])
            decision = "allow" if parts[2] == "a" else "block"
            app_prefix = parts[3]
            if pid:
                reqs = self.sg.app_requests()
                full_app = next((str(q.get("app_id", "")) for q in reqs if str(q.get("app_id", "")).startswith(app_prefix)), app_prefix)
                ok, info = self.sg.decide_app_approval(pid, {"app_id": full_app, "decision": decision})
                db.log_audit("telegram", f"app_{decision}", name, full_app)
                toast = f"{decision.title()}: {info}" if ok else f"Failed: {info}"
            edit_pair = self._app_approvals_menu()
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
