"""Background scheduler for ScreenGuard Plus Tier 1 automation."""

import datetime
import logging
import os
import threading
import time
from zoneinfo import ZoneInfo

from src import db, integrations, notifications

logger = logging.getLogger(__name__)


def _tz() -> ZoneInfo:
    name = db.get_setting("timezone", "") or os.environ.get("SGP_TIMEZONE", "Asia/Kolkata")
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def _hhmm_in_window(now_hhmm: str, start: str, end: str) -> bool:
    if start <= end:
        return start <= now_hhmm < end
    return now_hhmm >= start or now_hhmm < end


class BackgroundScheduler:
    def __init__(self, sg_client):
        self.sg = sg_client
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="sgp-scheduler", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as e:
                logger.exception("Scheduler tick error: %s", e)
            interval = int(os.environ.get("SGP_POLL_INTERVAL", "30") or 30)
            self._stop.wait(max(10, interval))

    def run_once(self):
        if not self.sg.configured:
            return
        now = datetime.datetime.now(_tz())
        today = now.strftime("%Y-%m-%d")

        profiles = self.sg.profiles()
        profile_names = {str(p.get("id")): (p.get("display_name") or p.get("name") or str(p.get("id"))) for p in profiles}

        # 1. Monitor pending time requests (instant Telegram one-tap alerts)
        self._check_time_requests(profile_names)

        # 2. Monitor pending app approval requests
        self._check_app_requests(profile_names)

        # 3. Profile snapshots, low-time/lock alerts, HA sensor push, rollover
        self._check_profiles(profiles, today)

        # 4. Agent offline / tamper monitoring
        self._check_agents()

        # 5. Time-windowed site rules / Focus Mode
        self._enforce_focus_rules(now)

        # 6. Auto-expire Vacation / Exception modes
        self._check_vacations()

        # 7. Daily summary digest
        self._check_daily_digest(now, today)

    def _check_time_requests(self, profile_names: dict[str, str]):
        seen = set(db.get_state("seen_time_requests", []) or [])
        reqs = self.sg.time_requests()
        new_seen = set()
        for q in reqs:
            qid = str(q.get("id", ""))
            if not qid:
                continue
            new_seen.add(qid)
            if qid not in seen:
                pid = str(q.get("profile_id", ""))
                pname = profile_names.get(pid, pid)
                reason = q.get("reason") or "Extra time requested"
                mins = q.get("requested_minutes") or q.get("minutes") or "?"
                notifications.notify_all(
                    f"Time Request: {pname}",
                    f"Requested: {mins}m\nReason: {reason}",
                    tg_buttons=notifications.time_request_buttons(qid),
                )
        db.set_state("seen_time_requests", sorted(new_seen))

    def _check_app_requests(self, profile_names: dict[str, str]):
        seen = set(db.get_state("seen_app_requests", []) or [])
        reqs = self.sg.app_requests()
        new_seen = set()
        for q in reqs:
            qid = str(q.get("id", q.get("app_id", "")))
            if not qid:
                continue
            new_seen.add(qid)
            if qid not in seen:
                pid = str(q.get("profile_id", ""))
                pname = profile_names.get(pid, pid)
                app_name = q.get("app_name") or q.get("name") or q.get("app_id") or "New app"
                notifications.notify_all(
                    f"New App Blocked: {pname}",
                    f"App: {app_name}\nOpen ScreenGuard Web UI to approve or deny.",
                )
        db.set_state("seen_app_requests", sorted(new_seen))

    def _check_profiles(self, profiles: list[dict], today: str):
        low_threshold = int(db.get_setting("low_time_alert_minutes", "10") or 10)
        low_alerted = db.get_state(f"low_alerted_{today}", {}) or {}
        lock_state = db.get_state("lock_state", {}) or {}
        rollover_enabled = db.get_setting("rollover_enabled", "0") == "1"
        rollover_cap = int(db.get_setting("rollover_cap_minutes", "30") or 30)

        for p in profiles:
            pid = str(p.get("id"))
            pname = p.get("display_name") or p.get("name") or pid
            st = self.sg.profile_status(pid)
            if not st:
                continue
            used_s = int(st.get("used_seconds", 0) or 0)
            rem_s = int(st.get("remaining_seconds", 0) or 0)
            limit_s = int(st.get("limit_seconds", st.get("daily_limit_seconds", 0)) or 0)
            locked = bool(st.get("locked") or st.get("is_locked"))

            db.save_usage_snapshot(today, pid, pname, used_s, rem_s, limit_s, locked)
            integrations.push_home_assistant_sensor(pid, pname, st)

            rem_m = rem_s // 60
            if 0 < rem_m <= low_threshold and not low_alerted.get(pid) and not locked:
                low_alerted[pid] = True
                notifications.notify_all(
                    f"Low Time: {pname}",
                    f"Only {rem_m} minutes remaining today.",
                    tg_buttons={
                        "inline_keyboard": [
                            [
                                {"text": "+15m", "callback_data": f"adj:{pid}:15"},
                                {"text": "+30m", "callback_data": f"adj:{pid}:30"},
                            ]
                        ]
                    },
                )

            prev_locked = lock_state.get(pid)
            if prev_locked is False and locked:
                notifications.notify_all(f"Session Locked: {pname}", "Time limit reached or manually locked.")
            lock_state[pid] = locked

            # Daily rollover (runs once per day per profile using yesterday's snapshot)
            if rollover_enabled and rollover_cap > 0:
                self._maybe_rollover(pid, pname, today, rollover_cap)

        db.set_state(f"low_alerted_{today}", low_alerted)
        db.set_state("lock_state", lock_state)

    def _maybe_rollover(self, pid: str, pname: str, today: str, cap_minutes: int):
        with db.connect() as conn:
            done = conn.execute(
                "SELECT 1 FROM rollover_log WHERE roll_date = ? AND profile_id = ?", (today, pid)
            ).fetchone()
            if done:
                return
            yesterday = (datetime.date.fromisoformat(today) - datetime.timedelta(days=1)).isoformat()
            snap = conn.execute(
                "SELECT remaining_seconds FROM usage_snapshots WHERE snap_date = ? AND profile_id = ?",
                (yesterday, pid),
            ).fetchone()
            if not snap:
                return
            carry = min(cap_minutes, max(0, int(snap["remaining_seconds"]) // 60))
            if carry <= 0:
                conn.execute(
                    "INSERT INTO rollover_log(roll_date, profile_id, carried_minutes, created_at) VALUES(?, ?, ?, ?)",
                    (today, pid, 0, int(time.time())),
                )
                return
        ok, info = self.sg.adjust_time(pid, carry, reason=f"Daily rollover from {yesterday}")
        if ok:
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO rollover_log(roll_date, profile_id, carried_minutes, created_at) VALUES(?, ?, ?, ?)",
                    (today, pid, carry, int(time.time())),
                )
            db.log_audit("scheduler", "rollover", pid, f"+{carry}m from {yesterday}")
            notifications.notify_all(f"Rollover Applied: {pname}", f"Carried over +{carry}m from yesterday.")

    def _check_agents(self):
        alert_enabled = db.get_setting("agent_offline_alert", "1") == "1"
        if not alert_enabled:
            return
        agents = self.sg.agents()
        prev = db.get_state("agent_online_state", {}) or {}
        for a in agents:
            aid = str(a.get("id", ""))
            name = a.get("display_name") or a.get("hostname") or aid
            online = bool(a.get("online", a.get("connected", True)))
            was_online = prev.get(aid)
            if was_online is True and not online:
                notifications.notify_all(f"Agent Offline: {name}", "Device went offline unexpectedly or agent stopped.")
            prev[aid] = online
        db.set_state("agent_online_state", prev)

    def _enforce_focus_rules(self, now: datetime.datetime):
        weekday = str(now.isoweekday())  # 1=Mon .. 7=Sun
        now_hhmm = now.strftime("%H:%M")
        with db.connect() as conn:
            rules = [dict(r) for r in conn.execute("SELECT * FROM focus_rules WHERE enabled = 1").fetchall()]

        for rule in rules:
            days = {d.strip() for d in rule["days"].split(",") if d.strip()}
            should_be_active = weekday in days and _hhmm_in_window(now_hhmm, rule["start_hhmm"], rule["end_hhmm"])
            was_active = bool(rule["active"])
            if should_be_active == was_active:
                continue
            domains = [d.strip() for d in rule["domains"].split(",") if d.strip()]
            pid = rule["profile_id"]
            if should_be_active:
                for d in domains:
                    self.sg.set_domain_blocked(pid, d, True)
                db.log_audit("scheduler", "focus_start", pid, f"{rule['name']}: blocked {len(domains)} domains")
                notifications.notify_all(f"Focus Mode Started: {rule['name']}", f"Blocked {len(domains)} sites.")
            else:
                for d in domains:
                    self.sg.set_domain_blocked(pid, d, False)
                db.log_audit("scheduler", "focus_end", pid, f"{rule['name']}: unblocked {len(domains)} domains")
                notifications.notify_all(f"Focus Mode Ended: {rule['name']}", f"Restored {len(domains)} sites.")
            with db.connect() as conn:
                conn.execute("UPDATE focus_rules SET active = ? WHERE id = ?", (1 if should_be_active else 0, rule["id"]))

    def _check_vacations(self):
        now_ts = int(time.time())
        with db.connect() as conn:
            expired = [
                dict(r)
                for r in conn.execute("SELECT * FROM vacations WHERE active = 1 AND end_at <= ?", (now_ts,)).fetchall()
            ]
            for v in expired:
                conn.execute("UPDATE vacations SET active = 0 WHERE id = ?", (v["id"],))
                db.log_audit("scheduler", "vacation_ended", v["profile_id"], v["reason"])
                notifications.notify_all("Vacation Mode Ended", f"Profile {v['profile_id']}: {v['reason']}")

    def _check_daily_digest(self, now: datetime.datetime, today: str):
        digest_time = db.get_setting("daily_digest_hhmm", "").strip()
        if not digest_time:
            return
        last_sent = db.get_state("last_digest_date", "")
        if last_sent == today or now.strftime("%H:%M") < digest_time:
            return
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT profile_name, used_seconds, remaining_seconds FROM usage_snapshots WHERE snap_date = ? ORDER BY profile_name",
                (today,),
            ).fetchall()
        if not rows:
            return
        lines = [
            f"• *{r['profile_name']}*: {r['used_seconds'] // 60}m used, {r['remaining_seconds'] // 60}m left"
            for r in rows
        ]
        notifications.notify_all(f"Daily Summary ({today})", "\n".join(lines))
        db.set_state("last_digest_date", today)
