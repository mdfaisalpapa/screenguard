"""REST API client for ScreenGuard Server (/api/v1) with auto re-login."""

import logging
import os
import threading
from typing import Any

import requests

logger = logging.getLogger(__name__)


def parse_status(raw: dict) -> dict:
    """Normalize ScreenGuard v1 /profiles/{id}/status into flat fields."""
    profile = raw.get("profile", raw) if isinstance(raw, dict) else {}
    today = profile.get("today", raw) if isinstance(profile, dict) else {}
    limit_min = today.get("limit_minutes")
    unlimited = limit_min is None and "limit_minutes" in today
    rem_min = today.get("remaining_minutes")
    used_min = today.get("used_minutes", 0) or 0
    enforce = today.get("enforce", "")
    locked = (enforce == "lock") or bool(today.get("parent_lock")) or bool(today.get("locked") or today.get("is_locked"))
    if rem_min is None and "remaining_seconds" in today:
        rem_min = int(today.get("remaining_seconds", 0) or 0) // 60
    if "used_seconds" in today and not today.get("used_minutes"):
        used_min = int(today.get("used_seconds", 0) or 0) // 60
    rem_min = max(0, int(rem_min or 0))
    used_min = max(0, int(used_min or 0))
    limit_i = int(limit_min or 0)
    return {
        "remaining_minutes": rem_min,
        "used_minutes": used_min,
        "limit_minutes": limit_i,
        "remaining_seconds": rem_min * 60,
        "used_seconds": used_min * 60,
        "limit_seconds": limit_i * 60,
        "unlimited": unlimited,
        "locked": locked,
        "enforce": enforce,
        "adjustments_minutes": int(today.get("adjustments_minutes", 0) or 0),
    }


class ScreenGuardClient:
    def __init__(
        self,
        server_url: str | None = None,
        username: str | None = None,
        password: str | None = None,
    ):
        self.server_url = (server_url or os.environ.get("SG_SERVER_URL", "http://localhost:8090")).rstrip("/")
        self.username = username or os.environ.get("SG_USERNAME", "admin")
        self.password = password or os.environ.get("SG_PASSWORD", "")
        self.api_base = f"{self.server_url}/api/v1"
        self._token: str | None = None
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.server_url and self.username and self.password)

    def update_credentials(self, server_url: str, username: str, password: str):
        with self._lock:
            self.server_url = server_url.rstrip("/")
            self.api_base = f"{self.server_url}/api/v1"
            self.username = username
            self.password = password
            self._token = None

    def login(self) -> bool:
        if not self.configured:
            return False
        try:
            r = requests.post(
                f"{self.api_base}/auth/login",
                json={"username": self.username, "password": self.password},
                timeout=8,
            )
            if r.ok:
                data = r.json()
                self._token = data.get("token")
                return bool(self._token)
            logger.warning("ScreenGuard login failed: HTTP %s %s", r.status_code, r.text[:200])
            return False
        except requests.RequestException as e:
            logger.warning("ScreenGuard login error: %s", e)
            return False

    def request(self, method: str, path: str, retry: bool = True, **kwargs) -> requests.Response | None:
        with self._lock:
            if not self._token and not self.login():
                return None
            token = self._token

        headers = dict(kwargs.pop("headers", {}))
        headers["Authorization"] = f"Bearer {token}"
        try:
            r = requests.request(
                method,
                f"{self.api_base}{path}",
                headers=headers,
                timeout=10,
                **kwargs,
            )
            if r.status_code == 401 and retry:
                with self._lock:
                    self._token = None
                    if not self.login():
                        return r
                return self.request(method, path, retry=False, **kwargs)
            return r
        except requests.RequestException as e:
            logger.warning("ScreenGuard API %s %s error: %s", method, path, e)
            return None

    def get_json(self, path: str, default: Any = None, **kwargs):
        r = self.request("GET", path, **kwargs)
        if r is not None and r.ok:
            try:
                return r.json()
            except ValueError:
                return default
        return default

    # --- Convenience wrappers ---

    def version(self) -> dict | None:
        try:
            r = requests.get(f"{self.api_base}/version", timeout=5)
            return r.json() if r.ok else None
        except requests.RequestException:
            return None

    def dashboard(self) -> dict | None:
        return self.get_json("/dashboard")

    def profiles(self) -> list[dict]:
        data = self.get_json("/profiles", {})
        if isinstance(data, list):
            return data
        return data.get("profiles", []) if isinstance(data, dict) else []

    def profile_status(self, profile_id: str) -> dict | None:
        raw = self.get_json(f"/profiles/{profile_id}/status")
        if not raw:
            return None
        return parse_status(raw)

    def agents(self) -> list[dict]:
        data = self.get_json("/agents", {})
        if isinstance(data, list):
            return data
        return data.get("agents", []) if isinstance(data, dict) else []

    def time_requests(self) -> list[dict]:
        data = self.get_json("/time-requests", {})
        return data.get("requests", []) if isinstance(data, dict) else []

    def decide_time_request(self, request_id: str, action: str, minutes: int | None = None) -> tuple[bool, str]:
        body: dict[str, Any] = {"action": action}
        if action != "decline" and minutes is not None:
            body["minutes"] = int(minutes)
        r = self.request("POST", f"/time-requests/{request_id}/decide", json=body)
        if r is not None and r.ok:
            return True, f"Request {action}d"
        return False, (r.text[:200] if r is not None else "No response from ScreenGuard server")

    def app_requests(self) -> list[dict]:
        data = self.get_json("/app-requests", {})
        if isinstance(data, list):
            return data
        return data.get("requests", []) if isinstance(data, dict) else []

    def decide_app_approval(self, profile_id: str, body: dict) -> tuple[bool, str]:
        r = self.request("POST", f"/profiles/{profile_id}/app-approvals/decision", json=body)
        if r is not None and r.ok:
            return True, "App decision applied"
        return False, (r.text[:200] if r is not None else "No response")

    def adjust_time(self, profile_id: str, minutes: int, reason: str = "ScreenGuard Plus", extend_window: bool = True) -> tuple[bool, str]:
        body = {
            "adjustment_minutes": int(minutes),
            "reason": reason,
            "extend_window": bool(extend_window),
        }
        r = self.request("POST", f"/profiles/{profile_id}/adjustments", json=body)
        if r is not None and r.ok:
            return True, f"Adjusted {minutes:+d}m"
        return False, (r.text[:200] if r is not None else "No response")

    def give_pass(self, profile_id: str, minutes: int) -> tuple[bool, str]:
        r = self.request("POST", f"/profiles/{profile_id}/pass", json={"minutes": int(minutes)})
        if r is not None and r.ok:
            return True, f"Pass granted for {minutes}m"
        return False, (r.text[:200] if r is not None else "No response")

    def end_pass(self, profile_id: str) -> tuple[bool, str]:
        r = self.request("DELETE", f"/profiles/{profile_id}/pass")
        if r is not None and r.ok:
            return True, "Pass ended"
        return False, (r.text[:200] if r is not None else "No response")

    def lock_now(self, profile_id: str) -> tuple[bool, str]:
        r = self.request("POST", f"/profiles/{profile_id}/lock-now")
        if r is not None and r.ok:
            return True, "Locked"
        return False, (r.text[:200] if r is not None else "No response")

    def unlock(self, profile_id: str) -> tuple[bool, str]:
        r = self.request("POST", f"/profiles/{profile_id}/unlock")
        if r is not None and r.ok:
            return True, "Unlocked"
        return False, (r.text[:200] if r is not None else "No response")

    def notify_profile(self, profile_id: str, message: str) -> tuple[bool, str]:
        r = self.request("POST", f"/profiles/{profile_id}/notify", json={"body": message})
        if r is not None and r.ok:
            return True, "Message sent"
        return False, (r.text[:200] if r is not None else "No response")

    def get_blocked_domains(self, profile_id: str) -> list[dict]:
        data = self.get_json(f"/profiles/{profile_id}/blocked-domains", {})
        if isinstance(data, list):
            return data
        return data.get("domains", []) if isinstance(data, dict) else []

    def set_domain_blocked(self, profile_id: str, domain: str, blocked: bool) -> bool:
        clean = domain.strip().lower().removeprefix("www.")
        if not clean:
            return False
        existing = {d.get("domain", "").lower(): d for d in self.get_blocked_domains(profile_id)}
        if clean in existing:
            did = existing[clean].get("id")
            r = self.request("PATCH", f"/profiles/{profile_id}/blocked-domains/{did}", json={"enabled": bool(blocked)})
        else:
            r = self.request("POST", f"/profiles/{profile_id}/blocked-domains", json={"domain": clean, "enabled": bool(blocked)})
        return r is not None and r.ok

    def delete_domain(self, profile_id: str, domain: str) -> bool:
        clean = domain.strip().lower().removeprefix("www.")
        existing = {d.get("domain", "").lower(): d for d in self.get_blocked_domains(profile_id)}
        if clean not in existing:
            return True
        did = existing[clean].get("id")
        r = self.request("DELETE", f"/profiles/{profile_id}/blocked-domains/{did}")
        return r is not None and r.ok

    def get_app_board(self, profile_id: str) -> dict:
        return self.get_json(f"/profiles/{profile_id}/apps", {}) or {}

    def adjust_app_group(self, profile_id: str, group_id: str, minutes: int) -> tuple[bool, str]:
        r = self.request(
            "POST",
            f"/profiles/{profile_id}/app-group-adjustments",
            json={"group_id": group_id, "minutes": int(minutes)},
        )
        if r is not None and r.ok:
            return True, f"Adjusted group {minutes:+d}m"
        return False, (r.text[:160] if r is not None else "No response")

    def trigger_agent_update(self, agent_id: str) -> tuple[bool, str]:
        r = self.request("POST", f"/agents/{agent_id}/update")
        if r is not None and r.ok:
            return True, "Update triggered"
        return False, (r.text[:160] if r is not None else "No response")

    def get_daily_limits(self, profile_id: str) -> list[dict]:
        data = self.get_json(f"/profiles/{profile_id}/daily-limits", {})
        if isinstance(data, list):
            return data
        return data.get("limits", []) if isinstance(data, dict) else []

    def set_daily_limits(self, profile_id: str, limits: list[dict]) -> tuple[bool, str]:
        r = self.request("PUT", f"/profiles/{profile_id}/daily-limits", json={"limits": limits})
        if r is not None and r.ok:
            return True, "Daily limits updated"
        return False, (r.text[:160] if r is not None else "No response")
