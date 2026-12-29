# Custom Features & Fork Integrations

This branch (`custom-features`) extends `adambie/screenguard` (`v0.10.38`) while keeping `main` clean for easy upstream syncs.

## Included right now (compiled & verified)

### 1. ScreenGuard Plus (inbuilt in Web UI at `/plus`) — `webui/plus/`
Integrated directly into `webui/app.py` as a Flask Blueprint sharing ScreenGuard's login session & Bootstrap light/dark theme (**no separate port `5055` service required**). Standalone copy also kept in `extras/screenguard-plus/`:
- Multi-channel notifications: **Telegram**, **ntfy**, **Discord**, **Gotify**
- Interactive **Telegram bot**: one-tap `+15m` / `+30m` / `Decline` buttons for time requests & low-time alerts, plus `/status`, `/add`, `/lock`, `/unlock`, `/pass`
- **Daily summary digest** (configurable `HH:MM`)
- **Chore / Reward time bank** (earn & redeem bonus minutes)
- **Daily rollover** (optional, capped unused minutes)
- **Curated category blocklists** (Social Media, Gaming, Video & Streaming, Chat & Messaging, AI Chatbots)
- **Focus / Homework Mode** (time-windowed domain blocking)
- **Vacation / Exception pass** (wraps ScreenGuard's `/pass` with auto-expiry tracking)
- **AdGuard Home sync** (pushes per-profile blocked domains)
- **Home Assistant REST sensor push** (`sensor.screenguard_<profile>_remaining_minutes`)
- **Agent offline / tamper alerts**
- **Usage snapshots & CSV / JSON export** (`/plus/export/usage.csv`, `/plus/export/usage.json`)
- **Audit log** of web UI, Telegram, and scheduler actions

### 2. Community fork integrations
- **`.github/workflows/sync-upstream.yml`** (`ptrsmk` `3c44bce`): Daily GitHub Action to sync `main` with `adambie/screenguard`
- **`packaging/` + `dist/` + `docs/install.md`** (`tserra30` `222e5fc`): Debian (`.deb`) installer wrapper package
- **`deploy/proxmox/`** (`ptrsmk` `46261fa`, `055fa1a`, `14e9913`): Proxmox LXC install, update, and rollback scripts + deployment guide
- **`update_repo` / `SCREENGUARD_REPO`** (`ptrsmk` `6ee31b9`): Agents & `install.sh` update from this fork instead of upstream
- **Configurable "save your work" window before lock** (`ptrsmk` `2de42a2`, server schema **v23**): Per-profile `save_window_seconds` (default `30s`)
- **UniFi network insight & profile-based internet policy** (`MrLuto` `adb9065`): `crates/server/src/unifi.rs`, `api/unifi.rs`, `webui/templates/unifi.html`
- **Account access/exemption policy & PAM docs** (`davidbrisebois` `230d3c7`): `crates/common/src/access.rs`, `docs/pam.md`

### 3. Tier 2 features (compiled & unit-tested)
- **SafeSearch / YouTube Restricted Mode DNS rewriting** (`crates/agent/src/dns_proxy.rs`): **Live** — CNAME redirects for Google, YouTube (moderate/strict), Bing, and DuckDuckGo via sentinel domains (`safesearch.screenguard.local`, `youtube-strict.screenguard.local`) — **2/2 tests passed**
- **Break reminder / Pomodoro tracker** (`crates/agent/src/breaks.rs`, wired into `heartbeat.rs` + `config.rs`): **Live (opt-in)** via `break_interval_minutes` (default `0` = off) & `break_duration_minutes` (default `5`) in `agent.toml` — **3/3 tests passed**
- **Server-side audit log & RBAC helper** (`crates/server/src/audit.rs`, `crates/server/src/api/audit.rs`): **Live** — initializes `audit_events` on startup and exposes `GET /api/v1/audit` (plus `ParentRole` enum) — **1/1 test passed**
- **Offline-safe time-windowed site schedules** (`crates/agent/src/site_schedules.rs`): Standalone module, overnight-safe domain schedule evaluator — **3/3 tests passed** (held back while `/plus` Focus Mode handles LAN schedules)
- **Cross-device Linux combined quota ledger** (`crates/server/src/shared_quota.rs`): Standalone module aggregating daily usage across multiple agents — **1/1 test passed** (held back until needed for multi-PC children)

## Fork features already present in upstream `main` (`v0.10.38`)
- `ptrsmk` `76f77e1` — reap desktop-notification helper processes
- `ptrsmk` `ffc864e` — DNS filter forwards to uplink resolver under `systemd-resolved`
- `ptrsmk` `19eb2d7` / `d0324ff` / `b51fec5` — forced logout reliability fixes (`session_kill.rs`)
- `edpsun` `94c7b5c` — resolve "today" in the agent's timezone

## Notes
- `site_schedules`, `shared_quota`, and `common::access` are intentionally kept as standalone, unit-tested modules until needed for offline-only PCs, multi-PC shared quotas, or custom PAM exemptions (upstream already runs `/usr/local/bin/screenguard-may-login` over D-Bus).
- `MrLuto` `5b91b02` (Windows agent + `agent-core` refactor) is intentionally skipped — it is 169 commits behind upstream and restructures the entire agent crate.
