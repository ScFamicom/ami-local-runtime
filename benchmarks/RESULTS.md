# Benchmark results — ami-local-runtime

Same workbook (`pme_financial_master.xlsx`), same aggregation (revenue per product category).
Measured on this machine with `tracemalloc` (peak Python memory) and `time.perf_counter` (wall time).

| Pipeline | Read + aggregate time (s) | Peak memory (MB) | Result groups | Group keys & counts match |
|---|---:|---:|---:|:---:|
| 1. Classic Python (`openpyxl`/`pandas`) | 67.75 | 122.1 | 5 | ✅ |
| 2. Sovereign (`python-calamine` Rust + DuckDB OLAP) | 23.26 | 61.2 | 5 | ✅ |

**Speed-up: 2.9x faster · peak memory: 2.0x lower** with the sovereign pipeline.

### Data fidelity (why `ca_net` sums differ)

The workbook intentionally contains ~3 % "dirty" numeric cells (French accounting
formats). The classic pipeline (`pd.to_numeric(errors="coerce")`) silently turns them
into `NaN` (**data loss**); the sovereign sanitizer recovers them as exact
`DECIMAL(18,4)` values. Recovered value on this run: **103249816.47 EUR** over
**499,778 sanitized cells** (222 unparseable anomalies traced in the
ingestion report). Group keys and transaction counts match exactly between both
pipelines.

## FinOps equation (36-month amortization)

- Local workstation (AVX2 CPU, 16 GB RAM), amortized over 36 months at ~95 EUR HT/month
  => **~3 420 EUR HT total cost of ownership**, fully sovereign, zero per-query cost.
- Cloud SaaS / API alternative: variable per-seat + per-query/API costs, plus the
  confidentiality risk (Cloud Act exposure, data egress) that no invoice can price.

```
FinOps = (local station amortie 36 mois)  vs  (cloud variable API + risque confidentialité)
        = ~3 420 EUR HT fixes et souverains  vs  coûts variables + fuite de données
```

> Numbers above are real measurements from this run — never estimated.
