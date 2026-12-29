"""ScreenGuard Plus — Tier 1 Companion Dashboard & Automation Service."""

import csv
import datetime
import io
import logging
import os
import secrets
import time
from functools import wraps

from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from src import blocklists, db, integrations, notifications
from src.notifications import TelegramBotPoller
from src.scheduler import BackgroundScheduler
from src.sg_client import ScreenGuardClient

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

app = Flask(__name__)
app.secret_key = os.environ.get("SGP_SECRET_KEY") or secrets.token_hex(32)

db.init_db()

sg = ScreenGuardClient(
    server_url=db.get_setting("sg_server_url") or os.environ.get("SG_SERVER_URL", "http://localhost:8090"),
    username=db.get_setting("sg_username") or os.environ.get("SG_USERNAME", "admin"),
    password=db.get_setting("sg_password") or os.environ.get("SG_PASSWORD", ""),
)

scheduler = BackgroundScheduler(sg)
tg_bot = TelegramBotPoller(sg)


def start_background_workers():
    if os.environ.get("SGP_DISABLE_WORKERS") == "1":
        return
    scheduler.start()
    tg_bot.start()


def require_login(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("sgp_auth"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper


def _admin_password() -> str:
    return db.get_setting("admin_password") or os.environ.get("SGP_ADMIN_PASSWORD", "")


@app.template_filter("fmt_ts")
def fmt_ts(ts):
    try:
        return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


@app.route("/health")
def health():
    ver = sg.version()
    return jsonify({
        "ok": True,
        "screenguard_reachable": ver is not None,
        "screenguard_version": ver.get("version") if ver else None,
        "sg_configured": sg.configured,
    })


@app.route("/login", methods=["GET", "POST"])
def login():
    admin_pw = _admin_password()
    if request.method == "POST":
        pw = request.form.get("password", "")
        if not admin_pw:
            if len(pw) < 6:
                flash("Please choose a password of at least 6 characters.", "warning")
            else:
                db.set_setting("admin_password", pw)
                session["sgp_auth"] = True
                flash("Admin password configured.", "success")
                return redirect(url_for("dashboard"))
        elif secrets.compare_digest(pw, admin_pw):
            session["sgp_auth"] = True
            return redirect(url_for("dashboard"))
        else:
            flash("Invalid password.", "danger")
    return render_template("login.html", setup_needed=not bool(admin_pw))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@require_login
def dashboard():
    ver = sg.version()
    profiles = sg.profiles() if sg.configured else []
    profile_cards = []
    balances = db.get_chore_balances()
    for p in profiles:
        pid = str(p.get("id"))
        st = sg.profile_status(pid) or {}
        profile_cards.append({
            "id": pid,
            "name": p.get("display_name") or p.get("name") or pid,
            "remaining_min": max(0, int(st.get("remaining_seconds", 0) or 0) // 60),
            "used_min": max(0, int(st.get("used_seconds", 0) or 0) // 60),
            "locked": bool(st.get("locked") or st.get("is_locked")),
            "bank_min": balances.get(pid, 0),
        })

    with db.connect() as conn:
        focus_rules = [dict(r) for r in conn.execute("SELECT * FROM focus_rules ORDER BY id DESC").fetchall()]
        vacations = [dict(r) for r in conn.execute("SELECT * FROM vacations WHERE active = 1 ORDER BY end_at ASC").fetchall()]
        audit = [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 30").fetchall()]
        snapshots = [dict(r) for r in conn.execute("SELECT * FROM usage_snapshots ORDER BY snap_date DESC, profile_name LIMIT 40").fetchall()]

    return render_template(
        "dashboard.html",
        sg_version=ver.get("version") if ver else None,
        sg_configured=sg.configured,
        profiles=profile_cards,
        chore_log=db.get_chore_log(20),
        focus_rules=focus_rules,
        vacations=vacations,
        audit=audit,
        snapshots=snapshots,
        categories=blocklists.CATEGORIES,
        settings=db.get_all_settings(),
    )


# ── Chore / Reward Bank ──────────────────────────────────────────────────────

@app.route("/chore/add", methods=["POST"])
@require_login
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
    return redirect(url_for("dashboard"))


@app.route("/chore/redeem", methods=["POST"])
@require_login
def chore_redeem():
    pid = request.form.get("profile_id", "").strip()
    mins = request.form.get("minutes", type=int) or 0
    bal = db.get_chore_balances().get(pid, 0)
    if mins <= 0 or mins > bal:
        flash(f"Invalid amount (available balance: {bal}m).", "warning")
        return redirect(url_for("dashboard"))
    ok, info = sg.adjust_time(pid, mins, reason="Redeemed reward bank")
    if ok:
        new_bal = db.adjust_chore_bank(pid, -mins, "Redeemed to ScreenGuard")
        db.log_audit("web", "chore_redeem", pid, f"-{mins}m -> balance {new_bal}m")
        flash(f"Redeemed {mins}m to ScreenGuard. Remaining bank: {new_bal}m.", "success")
    else:
        flash(f"Failed to adjust time in ScreenGuard: {info}", "danger")
    return redirect(url_for("dashboard"))


# ── Quick Actions & Vacation Mode ────────────────────────────────────────────

@app.route("/profile/<pid>/vacation", methods=["POST"])
@require_login
def start_vacation(pid):
    hours = request.form.get("hours", type=int) or 4
    reason = request.form.get("reason", "Holiday / Exception").strip()
    minutes = max(15, min(1440, hours * 60))
    ok, info = sg.give_pass(pid, minutes)
    if ok:
        end_at = int(time.time()) + minutes * 60
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO vacations(profile_id, reason, end_at, active, created_at) VALUES(?, ?, ?, 1, ?)",
                (pid, reason, end_at, int(time.time())),
            )
        db.log_audit("web", "vacation_start", pid, f"{minutes}m ({reason})")
        flash(f"Vacation/exception pass granted for {minutes}m.", "success")
    else:
        flash(f"Failed: {info}", "danger")
    return redirect(url_for("dashboard"))


# ── Curated Blocklists & AdGuard Sync ────────────────────────────────────────

@app.route("/blocklist/apply", methods=["POST"])
@require_login
def apply_blocklist():
    pid = request.form.get("profile_id", "").strip()
    cat_key = request.form.get("category", "").strip()
    action = request.form.get("action", "block")
    cat = blocklists.CATEGORIES.get(cat_key)
    if not pid or not cat:
        flash("Select a profile and category.", "warning")
        return redirect(url_for("dashboard"))
    blocked = action == "block"
    ok_count = sum(1 for d in cat["domains"] if sg.set_domain_blocked(pid, d, blocked))
    db.log_audit("web", f"blocklist_{action}", pid, f"{cat['label']} ({ok_count}/{len(cat['domains'])})")
    flash(f"{'Blocked' if blocked else 'Unblocked'} {ok_count}/{len(cat['domains'])} domains in {cat['label']}.", "success")
    return redirect(url_for("dashboard"))


@app.route("/adguard/sync/<pid>", methods=["POST"])
@require_login
def adguard_sync(pid):
    domains = [d.get("domain", "") for d in sg.get_blocked_domains(pid) if d.get("enabled", True)]
    ok, info = integrations.sync_adguard_blocked_domains(pid, domains)
    db.log_audit("web", "adguard_sync", pid, info)
    flash(info, "success" if ok else "warning")
    return redirect(url_for("dashboard"))


# ── Focus / Homework Mode (Time-windowed site rules) ─────────────────────────

@app.route("/focus/add", methods=["POST"])
@require_login
def focus_add():
    pid = request.form.get("profile_id", "").strip()
    name = request.form.get("name", "Homework Focus").strip()
    days = request.form.get("days", "1,2,3,4,5").strip()
    start_hhmm = request.form.get("start_hhmm", "16:00").strip()
    end_hhmm = request.form.get("end_hhmm", "18:00").strip()
    domains = request.form.get("domains", "").strip()
    if not pid or not domains:
        flash("Profile and domains are required.", "warning")
        return redirect(url_for("dashboard"))
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO focus_rules(profile_id, name, days, start_hhmm, end_hhmm, domains, enabled, active, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, 1, 0, ?)",
            (pid, name, days, start_hhmm, end_hhmm, domains, int(time.time())),
        )
    db.log_audit("web", "focus_add", pid, f"{name} {start_hhmm}-{end_hhmm}")
    flash(f"Focus rule '{name}' added.", "success")
    return redirect(url_for("dashboard"))


@app.route("/focus/<int:rule_id>/delete", methods=["POST"])
@require_login
def focus_delete(rule_id):
    with db.connect() as conn:
        conn.execute("DELETE FROM focus_rules WHERE id = ?", (rule_id,))
    db.log_audit("web", "focus_delete", str(rule_id))
    flash("Focus rule deleted.", "success")
    return redirect(url_for("dashboard"))


# ── Export (CSV / JSON) ──────────────────────────────────────────────────────

@app.route("/export/usage.csv")
@require_login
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
            r["snap_date"],
            r["profile_id"],
            r["profile_name"],
            r["used_seconds"] // 60,
            r["remaining_seconds"] // 60,
            r["limit_seconds"] // 60,
            bool(r["is_locked"]),
        ])
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=screenguard-usage.csv"},
    )


@app.route("/export/usage.json")
@require_login
def export_usage_json():
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM usage_snapshots ORDER BY snap_date DESC").fetchall()]
    return jsonify({"snapshots": rows})


# ── Settings & Test Notification ─────────────────────────────────────────────

SETTING_KEYS = [
    "sg_server_url",
    "sg_username",
    "sg_password",
    "tg_bot_token",
    "tg_chat_id",
    "ntfy_url",
    "discord_webhook_url",
    "gotify_url",
    "gotify_token",
    "adguard_url",
    "adguard_user",
    "adguard_pass",
    "adguard_client_map",
    "ha_url",
    "ha_token",
    "low_time_alert_minutes",
    "rollover_enabled",
    "rollover_cap_minutes",
    "daily_digest_hhmm",
    "agent_offline_alert",
    "timezone",
]


@app.route("/settings/save", methods=["POST"])
@require_login
def save_settings():
    for key in SETTING_KEYS:
        if key in request.form:
            val = request.form.get(key, "").strip()
            # Don't wipe stored secrets when left blank in password fields
            if key in ("sg_password", "tg_bot_token", "gotify_token", "adguard_pass", "ha_token") and not val:
                continue
            db.set_setting(key, val)

    sg.update_credentials(
        db.get_setting("sg_server_url") or os.environ.get("SG_SERVER_URL", "http://localhost:8090"),
        db.get_setting("sg_username") or os.environ.get("SG_USERNAME", "admin"),
        db.get_setting("sg_password") or os.environ.get("SG_PASSWORD", ""),
    )
    db.log_audit("web", "settings_saved")
    flash("Settings saved.", "success")
    return redirect(url_for("dashboard"))


@app.route("/settings/test-notify", methods=["POST"])
@require_login
def test_notify():
    res = notifications.notify_all("ScreenGuard Plus Test", "Notifications are working!")
    if res:
        flash(f"Test sent: {res}", "success")
    else:
        flash("No notification channel configured.", "warning")
    return redirect(url_for("dashboard"))


start_background_workers()

if __name__ == "__main__":
    host = os.environ.get("SGP_HOST", "127.0.0.1")
    port = int(os.environ.get("SGP_PORT", "5055"))
    app.run(host=host, port=port, debug=False)
