# Kabuji — Webull API Monitoring Web App

**Kabuji** (from 株 *kabu*, "stocks", and 自 *ji*, "self") is my personal stock portfolio monitoring and trading web application. I designed and built it to run my own investing workflow on top of the **Webull OpenAPI** (Thailand region): watching my portfolio, tracking positions by strategy, reading portfolio news, and placing orders from one place instead of the broker's app.

## What Kabuji is for

- **Monitor** — a dashboard for holdings, cash, and account value, backed by PostgreSQL.
- **Track by strategy** — a virtual sub-ledger on a single brokerage account: positions and cash belong to portfolios, while trading agents/strategies are attribution metadata. Several automated strategies can share one real account while their results stay cleanly separated.
- **Trade** — a trade router that places and tracks orders through the Webull OpenAPI trade client, with the broker token kept server-side only.
- **Stay informed** — a scheduled worker collects and summarizes news for the tickers I hold.
- **Journal** — a structured research journal for trade ideas, theses, and reviews.
- **Stay private** — Google OAuth sign-in with an owner-only area; nobody else can reach the trading functions.

## Showcase note

This repository is a **sanitized excerpt of a private, production system**, published for portfolio review. Credentials, environment files, broker tokens, deployment scripts, internal operations documents, and agent-orchestration internals have been removed, and configuration values are replaced with placeholders (see `.env.example`). It is not intended to be cloned and run as-is.

## Stack

- **Backend:** Python, FastAPI, pydantic-settings, PostgreSQL (schema in `database/schema.sql`)
- **Broker integration:** Webull OpenAPI SDK (account + trade APIs)
- **Frontend:** server-rendered pages and vanilla JS components (`frontend/`)
- **Packaging:** Docker (`Dockerfile`, `docker-compose.yml` with a Postgres service)

## Layout

```
app/            FastAPI application: routers, services, schemas, auth
database/       PostgreSQL schema
frontend/       Pages, workspaces, and UI components
monitoring/     VPS & AI-agent job/quota monitoring console (see its README)
config.py       Settings loaded from environment (.env)
webull_client.py  Standalone Webull account exploration script
sync_portfolio.py Portfolio synchronization helper
```

## Design points worth noting

- All secrets are environment-driven; no credentials exist anywhere in the codebase.
- The agent-position model separates *ownership* (the portfolio) from *attribution* (which agent or strategy made the trade). That keeps accounting simple while letting several automated strategies share one brokerage account safely, each with its own limits and kill-switch.
- Services are layered (`app/services`) behind thin routers (`app/routers`), with request/response shapes defined in `app/schemas`.
