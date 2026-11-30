[English](README.md) | [Français](README.fr.md)

# 🔒 ami-local-runtime — Sovereign Local Financial Runtime for SMEs

**Proof by execution:** a 100% local, sovereign financial analytics engine that runs a
100,000-row Excel ledger through a Rust-grade reader and an in-process OLAP engine —
with **zero cloud egress, zero Cloud Act exposure, and zero mandatory external API calls** —
while protecting critical Excel workbooks from formula corruption (the source file is
opened **read-only** and never modified).

## Executive Summary

SMEs keep their most sensitive numbers (margins, purchase costs, manager salaries) in
Excel workbooks. SaaS analytics tools force them to upload those files to foreign cloud
infrastructure (Cloud Act exposure, per-query billing, vendor lock-in).
**ami-local-runtime** proves the alternative is not only feasible but *faster*:

- **python-calamine** (Rust binding) reads the `.xlsx` read-only at native speed;
- **DuckDB** (in-process OLAP) computes analytics with strict `DECIMAL(18,4)` precision —
  no IEEE-754 float drift — and `NULLIF` protection on every division;
- **SQLite in WAL mode** acts as a separate OLTP staging queue for corrections, consolidated
  under an exclusive file-lock mutex into timestamped `Master_AAAAMMJJ_HHMM.xlsx` archives;
- **RBAC is physical**: three SQL views in DuckDB (`v_commercial`, `v_manager`,
  `v_direction_daf`) mask hidden columns at the engine level — a prompt-injection attempt
  asking for salaries as a *Commercial* is blocked **mechanically**, not by prompt wording;
- an optional **local Ollama** LLM (GGUF Q4_K_M) translates business questions into SQL;
  a deterministic rule-based fallback keeps the app **100% functional offline**.

## Architecture

```mermaid
flowchart LR
    subgraph GUI["Plan 1 — Streamlit GUI (src/app.py)"]
        U[Role selector<br/>Commercial / Manager / DAF] --> Q[Natural-language question]
    end
    subgraph LLM["Plan 2 — Local LLM + JSON metadata (src/llm_translator.py)"]
        Q --> M[config/schema_metadata.json]
        Q --> O[Local Ollama<br/>GGUF Q4_K_M — optional]
        Q --> F[Deterministic fallback<br/>100% offline]
        M --> SQL[Generated SQL, RBAC-validated]
        O --> SQL
        F --> SQL
    end
    subgraph OLTP["Plan 3 — SQLite WAL OLTP + mutex (src/oltp_staging.py)"]
        C[Corrections / entries] --> SQ[(staging_queue.db<br/>journal_mode=WAL)]
        SQ --> MX[Exclusive file-lock mutex]
        MX --> ARC[Master_AAAAMMJJ_HHMM.xlsx<br/>atomic archive]
    end
    subgraph OLAP["Plan 4 — Calamine Rust + DuckDB OLAP + RBAC views"]
        X[(pme_financial_master.xlsx<br/>read-only)] --> CA[python-calamine<br/>read-only]
        CA --> SA[sanitizer.py<br/>exact Decimal]
        SA --> DB[(DuckDB<br/>DECIMAL 18,4)]
        DB --> V1[v_commercial]
        DB --> V2[v_manager]
        DB --> V3[v_direction_daf]
        SQL --> G[execute_safe_query<br/>SELECT only, authorized view only]
        G --> V1 & V2 & V3
    end
```

Four strictly separated planes: **Streamlit GUI → local LLM + JSON metadata →
SQLite WAL OLTP / mutex → Calamine (Rust) + DuckDB OLAP with RBAC views.**

## Security & Cloud Act Immunity Model

| Threat | Mitigation (mechanical, not prompt-based) |
|---|---|
| Data egress to cloud | No cloud SDK in `requirements.txt`; the app runs fully offline; Docker binds to `127.0.0.1` only |
| Excel formula corruption | Source workbook opened **read-only** via python-calamine (which exposes no write API); the runtime never writes to it |
| Float drift on money | `DECIMAL(18,4)` in DuckDB + `decimal.Decimal` in Python; every division guarded by `NULLIF(x, 0)` |
| Privilege escalation / prompt injection | `execute_safe_query`: SELECT-only, base table `financial_ledger` forbidden for non-DAF roles, hidden columns (`salaire_resp_eur`, margins) rejected at SQL level, physical views mask columns |
| Concurrent archive corruption | SQLite WAL + exclusive file-lock mutex around dequeue; archives written atomically (temp file + `os.replace`) |
| Hardcoded secrets | None — everything is local; configuration via env vars (`AMI_OLLAMA_URL`, `AMI_OLLAMA_MODEL`) |

## Verified Benchmark Results

Measured by `benchmarks/run_benchmark.py` on this machine against the 100,000-row
workbook (`data/pme_financial_master.xlsx`, seed 42), same aggregation (revenue per
product category), wall time via `time.perf_counter`, peak Python memory via
`tracemalloc`. Full output: [`benchmarks/RESULTS.md`](benchmarks/RESULTS.md).

| Pipeline | Read + aggregate (s) | Peak memory (MB) | Groups | Group keys & counts match |
|---|---:|---:|---:|:---:|
| 1. Classic Python (`openpyxl`/`pandas`) | **67.75** | **122.1** | 5 | ✅ |
| 2. Sovereign (`python-calamine` Rust + DuckDB OLAP) | **23.26** | **61.2** | 5 | ✅ |

- **2.9× faster and 2.0× lower peak memory** with the sovereign pipeline.
- Data fidelity: the workbook intentionally contains ~3% "dirty" cells (French accounting
  formats). The classic pipeline silently coerces them to `NaN`; the sovereign sanitizer
  recovers **103,249,816.47 EUR** across **499,778 sanitized cells** (222 anomalies traced),
  as exact `DECIMAL(18,4)` — no float drift.

## FinOps Comparison

| Option | 36-month cost | Confidentiality |
|---|---:|---|
| **Local workstation** (AVX2 CPU, 16 GB RAM), amortized at ~95 EUR/month × 36 | **≈ 3,420 EUR (fixed)** | **Total — zero egress** |
| Cloud SaaS / per-query API analytics | Variable (seats + queries + egress) | Cloud Act exposure, vendor lock-in |

```
FinOps = amortized local workstation (36 months × ~95 EUR)  vs  variable cloud API costs + confidentiality risk
```

## Quickstart

### Local Python

```bash
cd ami-local-runtime
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt   # Windows
# source .venv/bin/activate && pip install -r requirements.txt # Linux/macOS

python src/generate_synthetic_data.py --rows 100000            # rebuild the dataset (seed=42)
python -m pytest -v                                            # must be 100% green
python benchmarks/run_benchmark.py                             # writes benchmarks/RESULTS.md
streamlit run src/app.py                                       # UI on http://localhost:8501
```

### Docker Compose

```bash
docker compose up --build        # http://localhost:8501 (bound to 127.0.0.1 only)
```

The `./data` volume is bind-mounted; no port is exposed beyond localhost.

## System Requirements

- CPU with **AVX2**, **16 GB RAM**
- Python **3.11+**
- Optional local LLM: **8–24 GB VRAM** for Ollama GGUF Q4_K_M
  (`AMI_OLLAMA_MODEL=qwen2.5-coder:7b-instruct-q4_K_M`) — the app and tests work
  100% offline without it via the deterministic fallback
- Linux / Docker (`python:3.11-slim`) — **no Windows COM / xlwings / VBA anywhere**

## Repository Layout

```
ami-local-runtime/
├── AGENTS.md                      # normative architecture/security/coding rules
├── README.md / README.fr.md       # this document, EN/FR
├── docs/EXECUTIVE_BRIEF_EN.md     # one-page executive brief (EMBA/CAIO)
├── LICENSE                        # MIT
├── requirements.txt               # pinned, cloud-free dependencies
├── Dockerfile                     # python:3.11-slim, Streamlit on :8501
├── docker-compose.yml             # localhost-only binding, ./data volume
├── config/schema_metadata.json    # semantic dictionary (LLM-injectable)
├── src/
│   ├── generate_synthetic_data.py # deterministic 100k-row dirty workbook (seed=42)
│   ├── sanitizer.py               # dirty cells -> exact Decimal, anomaly report
│   ├── ingest_engine.py           # Calamine -> DuckDB DECIMAL(18,4) + reports
│   ├── rbac_views.py              # 3 physical views + execute_safe_query guard
│   ├── oltp_staging.py            # SQLite WAL queue + mutex + timestamped archives
│   ├── llm_translator.py          # local Ollama + deterministic offline fallback
│   └── app.py                     # Streamlit COMEX UI
├── benchmarks/run_benchmark.py    # classic pandas vs Calamine+DuckDB, writes RESULTS.md
└── tests/                         # pytest: sanitizer, ingest/math, RBAC security, OLTP mutex, offline LLM
```

## Mandatory Verification Before Any Commit (see AGENTS.md)

```bash
python -m pytest -v                 # must be 100% green
python benchmarks/run_benchmark.py  # must run and regenerate benchmarks/RESULTS.md
```
