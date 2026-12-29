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
- **`.github/workflows/sync-upstream.yml`** (from `ptrsmk/screenguard` `3c44bce`): Daily GitHub Action to sync `main` with `adambie/screenguard`
- **`packaging/` + `dist/` + `docs/install.md`** (from `tserra30/screenguard` `222e5fc`): Debian (`.deb`) installer wrapper package
- **`deploy/proxmox/`** (from `ptrsmk/screenguard` `46261fa`, `055fa1a`, `14e9913`): Proxmox LXC install, update, and rollback scripts + full deployment guide
- **`update_repo` / `SCREENGUARD_REPO`** (ported from `ptrsmk/screenguard` `6ee31b9`): Agents & `install.sh` update from this fork instead of upstream
- **Configurable "save your work" window before lock** (ported from `ptrsmk/screenguard` `2de42a2`, server schema **v23**): Per-profile `save_window_seconds` (default `30s`) with critical warning & Web UI setting
- **UniFi network insight & profile-based internet policy** (ported from `MrLuto/screenguard` `adb9065`): `crates/server/src/unifi.rs`, `api/unifi.rs`, `webui/templates/unifi.html`

### 3. New Tier 2 features started
- **SafeSearch / YouTube Restricted Mode DNS rewriting** (`crates/agent/src/dns_proxy.rs`): CNAME redirects for Google, YouTube (moderate or strict), Bing, and DuckDuckGo via sentinel domains (`safesearch.screenguard.local`, `youtube-strict.screenguard.local`) — **2/2 unit tests passed**
- **Break reminder / Pomodoro tracker** (`crates/agent/src/breaks.rs`): Pure continuous-usage state machine (20-20-20 / Pomodoro) — **3/3 unit tests passed** (heartbeat/tray wiring pending)

## Fork features already present in upstream `main` (`v0.10.38`)
- `ptrsmk` `76f77e1` — reap desktop-notification helper processes
- `ptrsmk` `ffc864e` — DNS filter forwards to uplink resolver under `systemd-resolved` (`crates/agent/src/dns_proxy.rs`)
- `ptrsmk` `19eb2d7` / `d0324ff` / `b51fec5` — forced logout reliability fixes (`crates/agent/src/session_kill.rs`)
- `edpsun` `94c7b5c` — resolve "today" in the agent's timezone (`crates/server/src/remaining.rs`)

## Remaining work
- **Tier 2:**
  - Wire `BreakTracker` into `heartbeat.rs` + per-profile setting
  - Multi-parent RBAC (admin vs. viewer) & server-side audit log
  - Native offline-safe time-windowed site schedules inside `agent`
  - Cross-device Linux combined quota ledger
- **Optional community fork items:**
  - `davidbrisebois/screenguard` `230d3c7` — native glibc PAM module (`crates/pam`), per-account exemptions, WS sleep/resume
  - `MrLuto/screenguard` `5b91b02` — Windows agent + `agent-core` refactor (skipped: 169 commits behind upstream)
