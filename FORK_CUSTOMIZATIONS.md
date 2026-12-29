# Custom Features & Fork Integrations

This branch (`custom-features`) extends `adambie/screenguard` while keeping `main` clean for easy upstream syncs.

## Included right now (cleanly applied & verified)

### 1. Tier 1 Companion — `extras/screenguard-plus/`
Runs alongside ScreenGuard using `/api/v1` (no Rust rebuild required):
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

### 2. Cleanly cherry-picked commits from community forks
- **`.github/workflows/sync-upstream.yml`** (from `ptrsmk/screenguard` `3c44bce`): Daily GitHub Action to sync `main` with `adambie/screenguard`
- **`packaging/` + `dist/` + `docs/install.md`** (from `tserra30/screenguard` `222e5fc`): Debian (`.deb`) installer wrapper package
- **`deploy/proxmox/`** (from `ptrsmk/screenguard` `46261fa`, `055fa1a`, `14e9913`): Proxmox LXC install, update, and rollback scripts + full deployment guide

> Note: `ptrsmk` `76f77e1` (reap desktop-notification helpers) is already included in upstream `main` and produced an empty cherry-pick.

## Rust patches pending conflict resolution (requires `cargo check`)

These upstream-diverged Rust commits had merge conflicts against latest `main` and were **not** force-merged blindly because `rustc`/`cargo` is not installed on the authoring machine:

| Source fork | Commit | Feature | Conflicting files |
|---|---|---|---|
| `ptrsmk/screenguard` | `2de42a2` | Configurable "save your work" window before lock | `agent/db.rs`, `dbus.rs`, `enforcement.rs`, `i18n.rs`, `main.rs`, `common/models.rs`, `server/db.rs` |
| `ptrsmk/screenguard` | `ffc864e` | DNS filter forwards to network resolver under `systemd-resolved` | `agent/dns_proxy.rs` |
| `ptrsmk/screenguard` | `6ee31b9` | Use releases from fork repo in agent updater & `install.sh` | `agent/heartbeat.rs`, `install.sh` |
| `ptrsmk/screenguard` | `19eb2d7`, `d0324ff`, `b51fec5` | Forced logout reliability fixes (DM leader, compositor, KDE logout) | `agent/dbus.rs`, `agent/main.rs` |
| `davidbrisebois/screenguard` | `230d3c7` | WebSocket sleep/resume, optional PAM checks, per-account exemptions | `Cargo.lock`, `heartbeat.rs`, `ws_client.rs`, `common/lib.rs`, `server/db.rs`, `remaining.rs` |
| `edpsun/screenguard` | `94c7b5c` | Resolve "today" in agent timezone instead of server timezone | `server/api/profiles.rs`, `usage.rs`, `db.rs`, `remaining.rs`, `webui/app.py` |
| `MrLuto/screenguard` | `adb9065` | UniFi network insight & internet policy integration | `.github/workflows/windows.yml`, `README.md`, `server/api/mod.rs` |
| `MrLuto/screenguard` | `5b91b02` | Windows agent + shared `agent-core` refactor | Major refactor (169 commits behind upstream) |

Once Rust is installed (`rustup` + `libdbus-1-dev libssl-dev libsqlite3-dev`), port these one at a time and verify with `cargo check --workspace` (or via GitHub Actions CI).
