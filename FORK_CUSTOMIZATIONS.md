# Custom Features & Fork Integrations

This branch (`custom-features`) extends `adambie/screenguard` (`v0.10.38`) while keeping `main` clean for easy upstream syncs.

## Included right now (verified)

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
- **Usage snapshots & CSV / JSON export** (`/export/usage.csv`, `/export/usage.json`)
- **Audit log** of web UI, Telegram, and scheduler actions

### 2. Cleanly cherry-picked & ported commits from community forks
- **`.github/workflows/sync-upstream.yml`** (from `ptrsmk/screenguard` `3c44bce`): Daily GitHub Action to sync `main` with `adambie/screenguard`
- **`packaging/` + `dist/` + `docs/install.md`** (from `tserra30/screenguard` `222e5fc`): Debian (`.deb`) installer wrapper package
- **`deploy/proxmox/`** (from `ptrsmk/screenguard` `46261fa`, `055fa1a`, `14e9913`): Proxmox LXC install, update, and rollback scripts + full deployment guide
- **`update_repo` / `SCREENGUARD_REPO`** (ported from `ptrsmk/screenguard` `6ee31b9`): Configurable release repo so agents & `install.sh` update from this fork instead of being overwritten by upstream
- **Configurable "save your work" window before lock** (ported from `ptrsmk/screenguard` `2de42a2`, server schema **v23**): Per-profile `save_window_seconds` (default 30s) with critical warning & Web UI setting

## Fork features already present in upstream `main` (`v0.10.38`)
Verified directly in the repo — no cherry-pick needed:
- `ptrsmk` `76f77e1` — reap desktop-notification helper processes
- `ptrsmk` `ffc864e` — DNS filter forwards to uplink resolver under `systemd-resolved` (`crates/agent/src/dns_proxy.rs`)
- `ptrsmk` `19eb2d7` / `d0324ff` / `b51fec5` — forced logout reliability fixes (`crates/agent/src/session_kill.rs`)
- `edpsun` `94c7b5c` — resolve "today" in the agent's timezone (`crates/server/src/remaining.rs`)

## Remaining fork features still absent from upstream `main`
Verified `cargo check -p common -p server -p agent` passes on this machine (`rustc 1.101.0`, no extra `apt` dev libs needed). These diverged commits still need manual porting if desired:

| Source fork | Commit | Feature |
|---|---|---|
| `davidbrisebois/screenguard` | `230d3c7` | Native glibc PAM module (`crates/pam`), per-account exemptions, WS sleep/resume |
| `MrLuto/screenguard` | `adb9065` | UniFi network insight & profile-based internet policy |
| `MrLuto/screenguard` | `5b91b02` | Windows agent + shared `agent-core` refactor (169 commits behind upstream) |
