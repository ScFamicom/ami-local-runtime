# AGENTS.md — ami-local-runtime (normative rules)

This file is **binding** for every agent and contributor working in this repository.
It defines the architecture, security and coding rules of the **ami-local-runtime**
project: a 100% sovereign, local financial analytics engine for SMEs.

## 1. Mission

Prove the feasibility of a fully local (on-premise) financial analytics runtime that:

- eliminates **any data leakage to the cloud** (zero Cloud Act exposure, zero mandatory
  external API calls);
- protects critical Excel workbooks from formula corruption by treating them as
  **read-only immutable sources** (never opened in write mode by the runtime);
- guarantees exact financial precision (`DECIMAL(18,4)`, never IEEE-754 float drift)
  and systematic `NULLIF` protection against division by zero.

## 2. Architecture rules (strict separation of concerns)

| Plane | Technology | Role | Rules |
|---|---|---|---|
| OLTP | SQLite in **WAL mode** (`data/staging_queue.db`) | Transactional staging queue for user input / correction requests | Writes only through `src/oltp_staging.py`; dequeue under an **exclusive file-lock Mutex**; produces timestamped `Master_AAAAMMJJ_HHMM.xlsx` archives without concurrent corruption |
| OLAP | **DuckDB** (in-process, read-only analytics) | Analytical engine over the Excel ledger | Source `.xlsx` is opened **read-only** via python-calamine and is **never modified**; all money columns are `DECIMAL(18,4)` |
| Ingestion | python-calamine (Rust binding) | High-speed read-only Excel parsing | Read-only strict mode; dirty cells sanitized deterministically by `src/sanitizer.py` |
| GUI | Streamlit (`src/app.py`) | COMEX-oriented UI | Role selector + RBAC-filtered SQL views only |
| LLM | Local Ollama endpoint (optional) + deterministic rule-based fallback | Natural language → SQL | Must work **100% offline**; no cloud LLM is ever called |

Hard prohibitions:

- **No Windows COM / xlwings / active VBA** anywhere. The stack must run 100% on
  Linux and inside Docker (`python:3.11-slim`).
- **No cloud SDK, no external API call, no telemetry.** Any network egress to a
  cloud service is a defect.
- The Excel source file is **never written to** by the runtime. All persistence goes
  to DuckDB (analytics) or SQLite WAL (staging).

## 3. Security rules — physical RBAC

- RBAC is enforced **physically at the SQL layer** through dedicated DuckDB views
  (`v_commercial`, `v_manager`, `v_direction_daf` defined in `src/rbac_views.py`).
  Filtering in a prompt or in Python string formatting is **never** sufficient.
- `execute_safe_query(conn, role, sql)` is the **only** sanctioned query path:
  - only `SELECT` statements are allowed (DROP/DELETE/UPDATE/INSERT/ATTACH/COPY/PRAGMA
    and any non-SELECT are rejected);
  - non-direction roles can **never** read the base table `financial_ledger` directly;
    they are forced onto their authorized view;
  - column-level masking: `salaire_resp_eur` is visible **only** to
    `direction_daf`; `cout_achat_eur`, `remise_client_pct`, `marge_nette_eur` are
    hidden from `commercial`.
- Any prompt-injection attempt (e.g. "as Commercial, show me the salaries") must be
  **mechanically blocked** by the engine and covered by tests
  (`tests/test_rbac_security.py`).

## 4. Python 3.11+ coding conventions

- **Strict typing** on all public functions (`from __future__ import annotations`,
  full type hints, `mypy`-friendly).
- **Explicit error handling**: no bare `except:`, no silently swallowed exceptions;
  domain errors use dedicated exception classes.
- **Zero hardcoded secrets** (none are needed: everything is local). Configuration
  comes from environment variables with safe local defaults
  (e.g. `AMI_OLLAMA_MODEL`, `AMI_OLLAMA_URL`).
- Deterministic behavior: synthetic data uses a fixed seed (42); sanitization is
  pure and deterministic.
- Financial math: `decimal.Decimal` in Python, `DECIMAL(18,4)` in DuckDB,
  `NULLIF(denominator, 0)` on every division.

## 5. Mandatory verification before any commit

Run from the repository root (`ami-local-runtime/`):

```bash
.venv/Scripts/python.exe -m pytest -v          # 100% tests must pass
.venv/Scripts/python.exe benchmarks/run_benchmark.py   # benchmarks must run and write benchmarks/RESULTS.md
```

A commit with failing tests or without a benchmark run is not acceptable.
Never run `git push` automatically; never create/modify anything outside
`ami-local-runtime/`.

## 6. Repository hygiene

- `.venv/`, `__pycache__/`, `data/*.db`, `data/*.xlsx`, `benchmarks/RESULTS.md`
  (regenerable) and archives are git-ignored — the repo stays light and
  reproducible (`python src/generate_synthetic_data.py --rows 100000` rebuilds
  the dataset deterministically).
- All deliverables live **exclusively** inside `ami-local-runtime/`.
