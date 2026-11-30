[English](../README.md) | [Français](../README.fr.md)

# Executive Brief — ami-local-runtime
### Sovereign local financial analytics for SMEs · one page · for the Executive Committee

## Business Problem

SMEs keep their most sensitive figures — margins, purchase costs, manager salaries — in
Excel workbooks. Every SaaS analytics tool requires uploading those files to foreign
cloud infrastructure: exposure to extraterritorial legislation (US Cloud Act), variable
per-seat/per-query bills, and vendor lock-in. Meanwhile, opening the same workbooks in
shared tools risks formula corruption. **Decision needed:** keep paying for cloud
analytics with data-egress risk, or run the analytics entirely on a local workstation.

## Architectural Trade-Off

We deliberately chose a **deterministic, sovereign stack** over a naive "cloud LLM +
uploaded spreadsheet" approach:

- **Read-only ingestion** — the Excel file is opened by python-calamine (Rust), which
  exposes *no write API at all*: the source workbook cannot be corrupted by the runtime.
- **Exact money math** — DuckDB `DECIMAL(18,4)` + Python `Decimal`, with `NULLIF` on every
  division: no IEEE-754 float drift, no division-by-zero crashes.
- **Physical RBAC, not prompt-based** — three SQL views (`v_commercial`, `v_manager`,
  `v_direction_daf`) mask sensitive columns inside the engine. A prompt-injection asking
  for salaries as a *Commercial* is blocked mechanically by `execute_safe_query`.
- **Separation of duties** — SQLite in WAL mode is the OLTP staging queue for corrections,
  consolidated under an exclusive file-lock mutex into atomic timestamped archives; DuckDB
  is the read-only OLAP plane.
- **Local LLM, optional** — an on-premise Ollama model translates business questions into
  SQL; a deterministic rule-based fallback keeps everything working 100% offline, so the
  product never depends on an external API.

## Verified Performance & FinOps ROI

Measured on this machine by `benchmarks/run_benchmark.py` on the 100,000-row workbook
(seed 42), same aggregation, wall time + `tracemalloc` peak memory
(full detail: `benchmarks/RESULTS.md`):

| Pipeline | Time (s) | Peak memory (MB) | Result |
|---|---:|---:|---|
| Classic Python (openpyxl/pandas) | 67.75 | 122.1 | 5 groups |
| Sovereign (Calamine + DuckDB) | **23.26** | **61.2** | 5 groups, identical keys & counts |

- **2.9× faster, 2.0× less memory** than the classic pipeline — and it *recovers*
  **103,249,816.47 EUR** of value across **499,778 sanitized cells** (222 unparseable
  anomalies traced) that the classic pipeline silently drops to `NaN`
  (~3% deliberately dirty accounting cells).
- **FinOps:** a local AVX2 workstation amortized over 36 months at ~95 EUR/month
  ≈ **3,420 EUR fixed**, with zero per-query cost and zero data egress — versus variable
  cloud SaaS/API spend plus an unpriceable confidentiality risk.

## Risk & Compliance Controls

- **Zero cloud egress:** no cloud SDK in the dependency list; Docker binds to `127.0.0.1`
  only; the app and the full test suite (31 tests) run 100% offline.
- **Data integrity:** source workbook opened read-only (hash and mtime verified unchanged
  after a full 100k-row ingest); archives written atomically; SQLite WAL + exclusive
  mutex prevents concurrent-corruption.
- **Access control:** SELECT-only query path; base table forbidden to non-DAF roles;
  column-level masking enforced in SQL views; SQL-injection and prompt-injection attempts
  covered by automated tests and rejected mechanically.
- **No secrets in the repo:** configuration via environment variables only; `.env` files
  git-ignored; automated secret scan clean.

## Business Transferability

The same runtime pattern (read-only office files → local OLAP → physical RBAC views →
optional local LLM) transfers to any SME workflow where confidentiality matters:
invoicing, payroll summaries, sales pipelines, inventory margins. It runs on a standard
16 GB workstation or in a `python:3.11-slim` container, needs no GPU for the core product,
and gives the CFO a defensible answer to auditors: *the numbers never left the building.*
