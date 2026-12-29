"""ScreenGuard Plus Flask Blueprint — integrated directly into ScreenGuard Web UI (/plus)."""

import csv
import datetime
import io
import os
import time
from functools import wraps

from flask import (
    Blueprint,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from . import blocklists, db, integrations, notifications
from .notifications import TelegramBotPoller
from .scheduler import BackgroundScheduler
from .sg_client import ScreenGuardClient

plus_bp = Blueprint("plus", __name__, url_prefix="/plus")

_workers_started = False
_sg_client: ScreenGuardClient | None = None
_scheduler: BackgroundScheduler | None = None
_tg_bot: TelegramBotPoller | None = None


def _get_db_path() -> str:
    return os.environ.get(
        "SGP_DB_PATH",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "screenguard_plus.db"),
    )


def get_sg() -> ScreenGuardClient:
    global _sg_client
    if _sg_client is None:
        _sg_client = ScreenGuardClient(
            server_url=db.get_setting("sg_server_url") or os.environ.get("SERVER_URL", "http://localhost:8080"),
            username=db.get_setting("sg_username") or os.environ.get("SG_USERNAME", "admin"),
            password=db.get_setting("sg_password") or os.environ.get("SG_PASSWORD", ""),
        )
    return _sg_client


def _session_sg() -> ScreenGuardClient:
    """Use the logged-in ScreenGuard browser token when available, else stored creds."""
    token = session.get("token")
    server_url = os.environ.get("SERVER_URL", "http://localhost:8080")
    if token:
        client = ScreenGuardClient(server_url=server_url, username="", password="")
        client._token = token
        return client
    return get_sg()


def init_plus(app):
    """Initialize SQLite DB, register blueprint, and start background workers once."""
    global _workers_started, _scheduler, _tg_bot
    os.environ.setdefault("SGP_DB_PATH", _get_db_path())
    db.init_db()
    if "plus" not in app.blueprints:
        app.register_blueprint(plus_bp)

    @app.template_filter("sgp_fmt_ts")
    def sgp_fmt_ts(ts):
        try:
            return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
        except Exception:
            return ""

    if not _workers_started and os.environ.get("SGP_DISABLE_WORKERS") != "1":
        _workers_started = True
        sg = get_sg()
        _scheduler = BackgroundScheduler(sg)
        _tg_bot = TelegramBotPoller(sg)
        _scheduler.start()
        _tg_bot.start()


def require_sg_login(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if "token" not in session:
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper


@plus_bp.route("/")
@require_sg_login
def dashboard():
    sg = _session_sg()
    ver = sg.version()
    profiles = sg.profiles()
    balances = db.get_chore_balances()
    profile_cards = []
    for p in profiles:
        pid = str(p.get("id"))
        st = sg.profile_status(pid) or {}
        profile_cards.append({
            "id": pid,
            "name": p.get("display_name") or p.get("name") or pid,
            "remaining_min": int(st.get("remaining_minutes", 0) or 0),
            "used_min": int(st.get("used_minutes", 0) or 0),
            "unlimited": bool(st.get("unlimited")),
            "locked": bool(st.get("locked")),
            "bank_min": balances.get(pid, 0),
        })

    with db.connect() as conn:
        focus_rules = [dict(r) for r in conn.execute("SELECT * FROM focus_rules ORDER BY id DESC").fetchall()]
        vacations = [dict(r) for r in conn.execute("SELECT * FROM vacations WHERE active = 1 ORDER BY end_at ASC").fetchall()]
        audit = [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 30").fetchall()]
        snapshots = [dict(r) for r in conn.execute("SELECT * FROM usage_snapshots ORDER BY snap_date DESC, profile_name LIMIT 40").fetchall()]

    return render_template(
        "plus.html",
        sg_version=ver.get("version") if ver else None,
        bg_configured=get_sg().configured,
        profiles=profile_cards,
        focus_rules=focus_rules,
        vacations=vacations,
        audit=audit,
        snapshots=snapshots,
        categories=blocklists.CATEGORIES,
        settings=db.get_all_settings(),
    )


@plus_bp.route("/chore/add", methods=["POST"])
@require_sg_login
def chore_add():
    pid = request.form.get("profile_id", "").strip()
    mins = request.form.get("minutes", type=int) or 0
    reason = request.form.get("reason", "Completed chore").strip() or "Completed chore"
    if not pid or mins == 0:
        flash("Profile and non-zero minutes required.", "warning")
    else:
        bal = db.adjust_chore_bank(pid, mins, reason)
        db.log_audit("web", "chore_bank_add", pid, f"{mins:+d}m ({reason}) -> balance {bal}m")
        flash(f"Updated reward bank ({mins:+d}m). New balance: {bal}m.", "success")
    return redirect(url_for("plus.dashboard"))


@plus_bp.route("/chore/redeem", methods=["POST"])
@require_sg_login
def chore_redeem():
    pid = request.form.get("profile_id", "").strip()
    mins = request.form.get("minutes", type=int) or 0
    bal = db.get_chore_balances().get(pid, 0)
    if mins <= 0 or mins > bal:
        flash(f"Invalid amount (available balance: {bal}m).", "warning")
        return redirect(url_for("plus.dashboard"))
    ok, info = _session_sg().adjust_time(pid, mins, reason="Redeemed reward bank")
    if ok:
        new_bal = db.adjust_chore_bank(pid, -mins, "Redeemed to ScreenGuard")
        db.log_audit("web", "chore_redeem", pid, f"-{mins}m -> balance {new_bal}m")
        flash(f"Redeemed {mins}m to ScreenGuard. Remaining bank: {new_bal}m.", "success")
    else:
        flash(f"Failed to adjust time: {info}", "danger")
    return redirect(url_for("plus.dashboard"))


@plus_bp.route("/profile/<pid>/vacation", methods=["POST"])
@require_sg_login
def start_vacation(pid):
    hours = request.form.get("hours", type=int) or 2
    reason = request.form.get("reason", "Holiday / Exception").strip()
    minutes = max(15, min(1440, hours * 60))
    ok, info = _session_sg().give_pass(pid, minutes)
    if ok:
        end_at = int(time.time()) + minutes * 60
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO vacations(profile_id, reason, end_at, active, created_at) VALUES(?, ?, ?, 1, ?)",
                (pid, reason, end_at, int(time.time())),
            )
        db.log_audit("web", "vacation_start", pid, f"{minutes}m ({reason})")
        flash(f"Vacation pass granted for {minutes}m.", "success")
    else:
        flash(f"Failed: {info}", "danger")
    return redirect(url_for("plus.dashboard"))


@plus_bp.route("/blocklist/apply", methods=["POST"])
@require_sg_login
def apply_blocklist():
    pid = request.form.get("profile_id", "").strip()
    cat_key = request.form.get("category", "").strip()
    action = request.form.get("action", "block")
    cat = blocklists.CATEGORIES.get(cat_key)
    if not pid or not cat:
        flash("Select a profile and category.", "warning")
        return redirect(url_for("plus.dashboard"))
    sg = _session_sg()
    blocked = action == "block"
    ok_count = sum(1 for d in cat["domains"] if sg.set_domain_blocked(pid, d, blocked))
    db.log_audit("web", f"blocklist_{action}", pid, f"{cat['label']} ({ok_count}/{len(cat['domains'])})")
    flash(f"{'Blocked' if blocked else 'Unblocked'} {ok_count}/{len(cat['domains'])} domains in {cat['label']}.", "success")
    return redirect(url_for("plus.dashboard"))


@plus_bp.route("/adguard/sync/<pid>", methods=["POST"])
@require_sg_login
def adguard_sync(pid):
    domains = [d.get("domain", "") for d in _session_sg().get_blocked_domains(pid) if d.get("enabled", True)]
    ok, info = integrations.sync_adguard_blocked_domains(pid, domains)
    db.log_audit("web", "adguard_sync", pid, info)
    flash(info, "success" if ok else "warning")
    return redirect(url_for("plus.dashboard"))


@plus_bp.route("/focus/add", methods=["POST"])
@require_sg_login
def focus_add():
    pid = request.form.get("profile_id", "").strip()
    name = request.form.get("name", "Homework Focus").strip()
    days = request.form.get("days", "1,2,3,4,5").strip()
    start_hhmm = request.form.get("start_hhmm", "16:00").strip()
    end_hhmm = request.form.get("end_hhmm", "18:00").strip()
    domains = request.form.get("domains", "").strip()
    if not pid or not domains:
        flash("Profile and domains are required.", "warning")
        return redirect(url_for("plus.dashboard"))
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO focus_rules(profile_id, name, days, start_hhmm, end_hhmm, domains, enabled, active, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, 1, 0, ?)",
            (pid, name, days, start_hhmm, end_hhmm, domains, int(time.time())),
        )
    db.log_audit("web", "focus_add", pid, f"{name} {start_hhmm}-{end_hhmm}")
    flash(f"Focus rule '{name}' added.", "success")
    return redirect(url_for("plus.dashboard"))


@plus_bp.route("/focus/<int:rule_id>/delete", methods=["POST"])
@require_sg_login
def focus_delete(rule_id):
    with db.connect() as conn:
        conn.execute("DELETE FROM focus_rules WHERE id = ?", (rule_id,))
    db.log_audit("web", "focus_delete", str(rule_id))
    flash("Focus rule deleted.", "success")
    return redirect(url_for("plus.dashboard"))


@plus_bp.route("/export/usage.csv")
@require_sg_login
def export_usage_csv():
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT snap_date, profile_id, profile_name, used_seconds, remaining_seconds, limit_seconds, is_locked "
            "FROM usage_snapshots ORDER BY snap_date DESC, profile_name"
        ).fetchall()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["date", "profile_id", "profile_name", "used_minutes", "remaining_minutes", "limit_minutes", "locked"])
    for r in rows:
        writer.writerow([
            r["snap_date"], r["profile_id"], r["profile_name"],
            r["used_seconds"] // 60, r["remaining_seconds"] // 60, r["limit_seconds"] // 60,
            bool(r["is_locked"]),
        ])
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=screenguard-usage.csv"},
    )


@plus_bp.route("/export/usage.json")
@require_sg_login
def export_usage_json():
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM usage_snapshots ORDER BY snap_date DESC").fetchall()]
    return jsonify({"snapshots": rows})


SETTING_KEYS = [
    "sg_server_url", "sg_username", "sg_password",
    "tg_bot_token", "tg_chat_id", "ntfy_url", "discord_webhook_url",
    "gotify_url", "gotify_token", "adguard_url", "adguard_user",
    "adguard_pass", "adguard_client_map", "ha_url", "ha_token",
    "low_time_alert_minutes", "rollover_enabled", "rollover_cap_minutes",
    "daily_digest_hhmm", "agent_offline_alert", "timezone",
]


@plus_bp.route("/settings/save", methods=["POST"])
@require_sg_login
def save_settings():
    for key in SETTING_KEYS:
        if key in request.form:
            val = request.form.get(key, "").strip()
            if key in ("sg_password", "tg_bot_token", "gotify_token", "adguard_pass", "ha_token") and not val:
                continue
            db.set_setting(key, val)
    get_sg().update_credentials(
        db.get_setting("sg_server_url") or os.environ.get("SERVER_URL", "http://localhost:8080"),
        db.get_setting("sg_username") or os.environ.get("SG_USERNAME", "admin"),
        db.get_setting("sg_password") or os.environ.get("SG_PASSWORD", ""),
    )
    db.log_audit("web", "settings_saved")
    flash("Plus settings saved.", "success")
    return redirect(url_for("plus.dashboard"))


@plus_bp.route("/settings/test-notify", methods=["POST"])
@require_sg_login
def test_notify():
    res = notifications.notify_all("ScreenGuard Plus Test", "Notifications are working!")
    flash(f"Test sent: {res}" if res else "No notification channel configured.", "success" if res else "warning")
    return redirect(url_for("plus.dashboard"))
