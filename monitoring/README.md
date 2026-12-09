# Monitoring Console — VPS & AI-Agent Job/Quota Monitor

A small self-hosted monitoring console I built to run my multi-agent workflow on a single Oracle Cloud VPS. It answers three questions at a glance, from my phone:

1. **Jobs** — where is each agent job in the pipeline? Specs arrive as Markdown files, are screened for secrets, queued, deployed to a job folder, executed by a coding agent, and marked done/failed only after human review. Activation is gated by a PIN (salted SHA-256, with lockout after failed attempts).
2. **Quota** — how much AI-agent quota is left? A collector reads the agent CLI's usage report and shows 5-hour and weekly remaining percentages per model group, so long runs are planned against real limits instead of guessing.
3. **Machine & services** — is everything alive? VPS load, RAM, disk, uptime, a daily cloud-cost estimate, and health/release state of the production and staging deployments of my web app.

## How it works

- `monitors.py` — a collector (run on a 5-minute cron) that gathers quota, VPS, cost, and service health into one `state/monitors.json`. It never opens `.env` files, broker tokens, or secret-bearing logs, and every section is passed through a secret screener before it is written.
- `web/server.py` + `web/ui.py` — a dependency-free Python web console (standard library only) that renders the queue, quota, VPS, and service views from the state files. A 15-minute stale guard warns when the collector has stopped, instead of showing old numbers as if they were live.
- `coordinator.py` — scans for new job specs, screens them for secrets, prevents duplicate dispatch with a SHA-256 ledger, and deploys approved jobs into per-job folders.
- `secret_rules.py` — the pattern set used to screen specs and monitor output for credentials before anything is stored or displayed.

## Demo in this repo

This copy is **disconnected on purpose**: it ships with one captured sample snapshot in `state/monitors.json`, has all hostnames, addresses, and service URLs replaced with placeholders, and includes no PIN file, so job activation is disabled. It shows the real code and design of the running system without connecting to, or exposing, any live infrastructure.
