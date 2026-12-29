"""Optional external integrations: AdGuard Home sync & Home Assistant REST."""

import base64
import json
import logging
import os
import urllib.request

from src import db

logger = logging.getLogger(__name__)


def _cfg(key: str, env_key: str) -> str:
    return (db.get_setting(key, "") or os.environ.get(env_key, "")).strip()


# ── AdGuard Home ─────────────────────────────────────────────────────────────

def _ag_headers(user: str, password: str) -> dict:
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}", "Content-Type": "application/json"}


def _ag_client_map() -> dict[str, str]:
    raw = _cfg("adguard_client_map", "ADGUARD_CLIENT_MAP")
    mapping: dict[str, str] = {}
    for pair in raw.split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            if k.strip() and v.strip():
                mapping[k.strip()] = v.strip()
    return mapping


def sync_adguard_blocked_domains(profile_id: str, domains: list[str]) -> tuple[bool, str]:
    """Push per-profile blocked domains as AdGuard Home user rules."""
    base = _cfg("adguard_url", "ADGUARD_URL").rstrip("/")
    user = _cfg("adguard_user", "ADGUARD_USER")
    password = _cfg("adguard_pass", "ADGUARD_PASS")
    if not base or not user:
        return False, "AdGuard Home not configured"

    client_ip = _ag_client_map().get(str(profile_id), "")
    headers = _ag_headers(user, password)
    marker = f"# screenguard-plus:profile={profile_id}"

    try:
        # Read current rules
        req = urllib.request.Request(f"{base}/control/filtering/status", headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=8) as resp:
            status = json.loads(resp.read().decode("utf-8"))
        current_rules: list[str] = status.get("user_rules") or []

        # Strip old rules managed for this profile
        kept: list[str] = []
        skip_block = False
        for line in current_rules:
            if line.strip() == marker:
                skip_block = True
                continue
            if line.strip() == f"{marker}:end":
                skip_block = False
                continue
            if not skip_block:
                kept.append(line)

        new_block = [marker]
        for d in sorted({d.strip().lower().removeprefix("www.") for d in domains if d.strip()}):
            if client_ip:
                new_block.append(f"||{d}^$client='{client_ip}'")
            else:
                new_block.append(f"||{d}^")
        new_block.append(f"{marker}:end")

        payload = {"rules": kept + new_block}
        req2 = urllib.request.Request(
            f"{base}/control/filtering/set_rules",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req2, timeout=8):
            return True, f"Synced {len(domains)} domains to AdGuard Home"
    except Exception as e:
        logger.warning("AdGuard sync failed: %s", e)
        return False, str(e)


# ── Home Assistant ───────────────────────────────────────────────────────────

def push_home_assistant_sensor(profile_id: str, profile_name: str, status: dict) -> tuple[bool, str]:
    """Push remaining minutes & lock state as a Home Assistant sensor."""
    ha_url = _cfg("ha_url", "HA_URL").rstrip("/")
    ha_token = _cfg("ha_token", "HA_TOKEN")
    if not ha_url or not ha_token:
        return False, "Home Assistant not configured"

    safe_id = "".join(ch if ch.isalnum() else "_" for ch in str(profile_id).lower())
    entity_id = f"sensor.screenguard_{safe_id}_remaining_minutes"
    rem_mins = max(0, int(status.get("remaining_seconds", 0) or 0) // 60)
    used_mins = max(0, int(status.get("used_seconds", 0) or 0) // 60)
    locked = bool(status.get("locked") or status.get("is_locked"))

    payload = {
        "state": rem_mins,
        "attributes": {
            "friendly_name": f"ScreenGuard {profile_name} Remaining",
            "unit_of_measurement": "min",
            "icon": "mdi:timer-sand",
            "profile_id": str(profile_id),
            "used_minutes": used_mins,
            "locked": locked,
        },
    }
    try:
        req = urllib.request.Request(
            f"{ha_url}/api/states/{entity_id}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=6):
            return True, f"Updated {entity_id}"
    except Exception as e:
        logger.warning("Home Assistant push failed: %s", e)
        return False, str(e)
