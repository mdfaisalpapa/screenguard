# ScreenGuard Plus (Tier 1 Companion)

A lightweight Python/Flask companion service that adds **Tier 1 features** on top of ScreenGuard's REST API (`http://localhost:8090/api/v1`) **without modifying upstream ScreenGuard binaries or Web UI**.

## Included Features
- **Multi-channel alerts:** Telegram, ntfy, Discord webhooks, Gotify
- **Interactive Telegram bot:** One-tap `+15m` / `+30m` / `Decline` buttons for time requests & low-time alerts, plus `/status`, `/add`, `/lock`, `/unlock`, `/pass`
- **Daily summary digest** (configurable `HH:MM`)
- **Chore / Reward time bank** (earn & redeem bonus minutes into ScreenGuard)
- **Daily rollover** (optional, capped unused minutes carried forward)
- **Curated category blocklists** (Social Media, Gaming, Video & Streaming, Chat & Messaging, AI Chatbots)
- **Focus / Homework Mode** (time-windowed domain blocking)
- **Vacation / Exception pass** (wraps ScreenGuard's `/pass` with auto-expiry tracking)
- **AdGuard Home sync** (pushes per-profile blocked domains)
- **Home Assistant REST sensor push** (`sensor.screenguard_<profile>_remaining_minutes`)
- **Agent offline / tamper alerts**
- **Usage snapshots & CSV / JSON export** (`/export/usage.csv`, `/export/usage.json`)
- **Audit log** of actions taken via Web UI, Telegram, and scheduler

## Quick Start
```bash
cd /home/mdfaisal/screenguard-plus
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
cp .env.example .env
# Edit .env (set SGP_ADMIN_PASSWORD, SG_USERNAME, SG_PASSWORD, optional Telegram/AdGuard/HA)
./venv/bin/python app.py
```
Open `http://127.0.0.1:5055` in your browser.

## Optional systemd service
```bash
sudo cp screenguard-plus.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now screenguard-plus
```

> **Note:** ScreenGuard itself stays completely untouched on ports `5000` (Web UI) and `8090` (Server API).
