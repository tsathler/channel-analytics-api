# Channel Analytics API (Portfolio Edition — Fake Data)

Read-only multi-channel YouTube analytics platform built with **TypeScript + React + Vite**, **FastAPI**, **PostgreSQL 16**, **SQLAlchemy 2.x / Alembic**, **pytest**, **Docker**, **GitHub Actions**, and a **read-only MCP server**.

> **Portfolio notice:** Every channel, video, metric, impression count, and CTR in this repository is **100% synthetic (`demo_fake`)**. No real channels, handles, OAuth tokens, or private datasets are included.

## Dashboard Preview (`demo_fake`)

![Channel Analytics Dashboard — Demo Fake](docs/dashboard-demo.png)

## Problem

Managing multiple YouTube channels with spreadsheets fails because:
1. **YouTube Data API v3** (real-time views/likes) and **YouTube Analytics API v2** (consolidated retention/subscribers) operate on different clocks (~48–72h lag).
2. Confusing API lag with "zero conversion" leads to killing winning formats prematurely.
3. Thumbnail impressions and CTR require the asynchronous **YouTube Reporting API** (`channel_reach_basic_a1`).
4. Letting LLMs run raw SQL or write actions against production databases introduces injection and mutation risks.

## Architecture

- **API Layer (`src/channel_analytics/api.py`):** FastAPI + Pydantic v2 with Bearer session auth (`scrypt` password hashing + `HMAC-SHA256` tokens) and RBAC (`admin` / `viewer`).
- **Persistence (`src/channel_analytics/models.py`, `alembic/`):** PostgreSQL 16 with SQLAlchemy 2.x and Alembic migrations (`0001_initial`, `0002_video_reach_daily`).
- **Data Ingestion (`collector.py`, `reporting.py`, `daily_job.py`):** Strictly read-only (`youtube.readonly`, `yt-analytics.readonly`), explicit lag classification (`consolidado`, `lag_parcial`, `lag_total`), fault-isolated daily runs, and OAuth Testing-mode expiry alerts (`token_health.py`).
- **Reporting (`reporter.py`, `demo.py`):** Decision-first Markdown reports separating real-time vs consolidated metrics, root cause (`lag` vs `amostra_pequena` vs `desempenho_real`), 3 possible interpretations, and recursive predictions.
- **Read-Only MCP Layer (`mcp_server.py`, `security.py`):** Exposes **only 5 tools** (`list_channels`, `get_channel_metrics`, `compare_ab_test`, `suggest_next_test`, `get_policy`) over both stdio JSON-RPC 2.0 and HTTP (`POST /mcp/call`).

## Security Guardrails

- **Read-only YouTube scopes** (`youtube.readonly`, `yt-analytics.readonly`) — no upload, edit, or publish endpoints exist.
- **No free SQL** in MCP; strict tool allowlist (`403` for unknown tools).
- **Row limit** enforced from DB policy (`mcp_max_rows <= 50`) and **query timeout** (`set_progress_handler`).
- **Sensitive data masking** (emails, Bearer tokens, OAuth tokens, DB URL passwords, file paths).
- **Prompt-injection defense** on both input arguments (`400` blocked) and untrusted external titles (`[UNTRUSTED_DATA_FLAGGED]`).
- **Audit logging** (`audit_log`) for every allowed and blocked MCP/job action.
- **Secrets out of Git** (`.gitignore` excludes `config/channels.local.json`, `secrets/`, `data/`, `reports/`, `logs/`, `*.db`).

## Quick Start (Docker Compose + PostgreSQL 16)

```bash
docker compose up -d --build postgres api
# Healthcheck
curl http://127.0.0.1:8001/health
# OpenAPI docs: http://127.0.0.1:8001/docs
```

### Seed fake data & generate the comparative demo report

```bash
docker compose exec -T api python -c "
from channel_analytics.demo import seed_demo_postgres
seed_demo_postgres('postgresql+psycopg://analytics:analytics_demo@postgres:5432/channel_analytics_demo', 'reports/demo_comparative_report.md')
"
```

## Run Tests

```bash
export PYTHONPATH=src
pytest -v
```

### Test against PostgreSQL 16

```bash
export PYTHONPATH=src
export DATABASE_URL=postgresql+psycopg://analytics:analytics_demo@127.0.0.1:5433/channel_analytics_demo
export TEST_DATABASE_URL=$DATABASE_URL
alembic upgrade head
pytest -v
```

## Project Layout

```text
├── alembic/                 # PostgreSQL/SQLite migrations (0001_initial, 0002_video_reach_daily)
├── config/channels.example.json
├── src/channel_analytics/
│   ├── api.py               # FastAPI + RBAC + CRUD + metrics + report + HTTP MCP
│   ├── auth.py              # scrypt + HMAC-SHA256 tokens
│   ├── collector.py         # Data API v3 + Analytics API v2 + lag detection
│   ├── daily_job.py         # Fault-isolated daily runner + OAuth alerts
│   ├── demo.py              # Synthetic seed (incl. demo_fake CTR/impressions)
│   ├── mcp_server.py        # 5 read-only MCP tools (JSON-RPC 2.0 stdio)
│   ├── models.py            # SQLAlchemy 2.x schema
│   ├── reporter.py          # Decision-first Markdown reporter
│   ├── reporting.py         # YouTube Reporting API (channel_reach_basic_a1)
│   ├── schemas.py           # Pydantic v2 schemas
│   ├── security.py          # Masking, prompt-injection guard, query timeout
│   └── token_health.py      # Testing-mode 7-day OAuth expiry monitor
├── tests/                   # Unit, FastAPI/Postgres, Reporting API & security tests
├── Dockerfile
├── docker-compose.yml
└── .github/workflows/ci.yml
```

## Sample Comparative Report (`demo_fake`)

| Channel | Views (Data API) | Subs | Views (Ana.) | Subs/1k | Impressions (`demo_fake`) | CTR (`demo_fake`) | Lag |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Lab Curto Demo** (`@labcurtodemo`) | 124,500 | 420 | 59,200 | 2.08 | 408,000 | 7.75% | 2/3 |
| **Ensaio Longo Demo** (`@ensaiolongodemo`) | 19,800 | 185 | 16,150 | 3.72 | 251,000 | 5.25% | 1/2 |
| **Narrativa Demo** (`@narrativademo`) | 6,400 | 64 | 3,920 | 3.57 | 52,000 | 6.80% | 1/2 |

## License

MIT — see [LICENSE](LICENSE).
