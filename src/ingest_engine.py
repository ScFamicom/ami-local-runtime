"""Ingestion engine: python-calamine (Rust, read-only) -> DuckDB OLAP.

The Excel source workbook is opened **read-only** and is never modified.
All monetary columns are loaded as ``DECIMAL(18,4)`` (exact decimal, no
IEEE-754 float drift). Every division in analytical SQL is protected with
``NULLIF``.
"""

from __future__ import annotations

import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
from python_calamine import CalamineWorkbook

from src.sanitizer import SanitizeReport, sanitize_date, sanitize_numeric, sanitize_text

# Column -> (sanitizer kind). Monetary columns are DECIMAL(18,4) in DuckDB.
NUMERIC_COLUMNS = {"ca_brut_eur", "cout_achat_eur", "remise_client_pct", "marge_nette_eur", "salaire_resp_eur"}
DATE_COLUMNS = {"date_op"}
TEXT_COLUMNS = {"tx_id", "entite_site", "cat_produit", "code_commercial", "statut_reglement"}

LEDGER_DDL = """
CREATE TABLE financial_ledger (
    tx_id             VARCHAR PRIMARY KEY,
    date_op           DATE,
    entite_site       VARCHAR,
    cat_produit       VARCHAR,
    code_commercial   VARCHAR,
    ca_brut_eur       DECIMAL(18, 4),
    cout_achat_eur    DECIMAL(18, 4),
    remise_client_pct DECIMAL(18, 4),
    marge_nette_eur   DECIMAL(18, 4),
    salaire_resp_eur  DECIMAL(18, 4),
    statut_reglement  VARCHAR
)
"""

# Analytical synthesis by product category.
# ca_net, marge brute, taux de marge (NULLIF-protected), margin alert < 15%.
CATEGORY_SUMMARY_SQL = """
SELECT
    cat_produit,
    COUNT(*)                                   AS nb_transactions,
    SUM(ca_brut_eur)                           AS ca_brut_eur,
    SUM(ca_brut_eur * (1 - remise_client_pct / 100))
                                               AS ca_net_eur,
    SUM(ca_brut_eur * (1 - remise_client_pct / 100) - cout_achat_eur)
                                               AS marge_brute_eur,
    CAST(100 * SUM(ca_brut_eur * (1 - remise_client_pct / 100) - cout_achat_eur)
         / NULLIF(SUM(ca_brut_eur * (1 - remise_client_pct / 100)), 0)
         AS DECIMAL(18, 4))                    AS taux_marge_pct,
    (CAST(100 * SUM(ca_brut_eur * (1 - remise_client_pct / 100) - cout_achat_eur)
          / NULLIF(SUM(ca_brut_eur * (1 - remise_client_pct / 100)), 0)
          AS DECIMAL(18, 4)) < 15)              AS margin_alert
FROM financial_ledger
GROUP BY cat_produit
ORDER BY ca_net_eur DESC
"""

MARGIN_ALERTS_SQL = """
SELECT
    tx_id, date_op, entite_site, cat_produit, code_commercial,
    ca_brut_eur, remise_client_pct, cout_achat_eur, marge_nette_eur,
    CAST(100 * marge_nette_eur
         / NULLIF(ca_brut_eur * (1 - remise_client_pct / 100), 0)
         AS DECIMAL(18, 4)) AS taux_marge_pct
FROM financial_ledger
WHERE CAST(100 * marge_nette_eur
           / NULLIF(ca_brut_eur * (1 - remise_client_pct / 100), 0)
           AS DECIMAL(18, 4)) < 15
ORDER BY taux_marge_pct ASC
LIMIT 100
"""


def read_workbook_rows(path: str | Path, sheet_name: str | None = None) -> tuple[list[str], list[list[Any]]]:
    """Read an .xlsx **read-only** via python-calamine. Returns (header, rows)."""
    wb = CalamineWorkbook.from_path(str(path))
    names = wb.sheet_names
    sheet = sheet_name if sheet_name in names else names[0]
    raw = wb.get_sheet_by_name(sheet).to_python()
    if not raw:
        return [], []
    header = [str(c) if c is not None else "" for c in raw[0]]
    return header, raw[1:]


def ingest_workbook(path: str | Path, db_path: str | Path | None = None,
                    create_views: bool = True) -> tuple[duckdb.DuckDBPyConnection, dict[str, Any]]:
    """Ingest an Excel workbook into DuckDB.

    Returns the DuckDB connection and a structured ingestion report:
    calamine read time, duckdb load time, rows ingested, cells sanitized,
    anomalies and margin alerts detected.
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"workbook not found: {path}")

    report = SanitizeReport()

    t0 = time.perf_counter()
    header, raw_rows = read_workbook_rows(path)
    calamine_seconds = time.perf_counter() - t0
    col_index = {name: i for i, name in enumerate(header)}
    missing = [c for c in NUMERIC_COLUMNS | DATE_COLUMNS | TEXT_COLUMNS if c not in col_index]
    if missing:
        raise ValueError(f"workbook is missing expected columns: {missing}")

    t1 = time.perf_counter()
    conn = duckdb.connect(str(db_path) if db_path else ":memory:")
    conn.execute("SET preserve_insertion_order=true")
    conn.execute(LEDGER_DDL)

    def _cell(row: list[Any], col: str) -> Any:
        i = col_index[col]
        return row[i] if i < len(row) else None

    def _lit(v: Any) -> str:
        """Render a Python value as an exact SQL literal (Decimal stays exact)."""
        if v is None:
            return "NULL"
        if isinstance(v, Decimal):
            return str(v)
        if isinstance(v, bool):
            return "TRUE" if v else "FALSE"
        if isinstance(v, (int, float)):
            return repr(v)
        return "'" + str(v).replace("'", "''") + "'"

    batch: list[list[Any]] = []
    rows_ingested = 0
    BATCH = 2000
    for row in raw_rows:
        rec: list[Any] = []
        for col in header:
            raw = _cell(row, col)
            if col in NUMERIC_COLUMNS:
                rec.append(sanitize_numeric(raw, column=col, report=report))
            elif col in DATE_COLUMNS:
                rec.append(sanitize_date(raw))
            else:
                rec.append(sanitize_text(raw))
        batch.append(rec)
        if len(batch) >= BATCH:
            values_sql = ", ".join("(" + ", ".join(_lit(v) for v in r) + ")" for r in batch)
            conn.execute(f"INSERT INTO financial_ledger VALUES {values_sql}")
            rows_ingested += len(batch)
            batch.clear()
    if batch:
        values_sql = ", ".join("(" + ", ".join(_lit(v) for v in r) + ")" for r in batch)
        conn.execute(f"INSERT INTO financial_ledger VALUES {values_sql}")
        rows_ingested += len(batch)

    duckdb_seconds = time.perf_counter() - t1

    if create_views:
        from src.rbac_views import create_rbac_views
        create_rbac_views(conn)

    alerts = conn.execute(f"SELECT COUNT(*) FROM ({MARGIN_ALERTS_SQL})").fetchone()[0]

    ingestion_report: dict[str, Any] = {
        "workbook": str(path),
        "calamine_read_seconds": round(calamine_seconds, 4),
        "duckdb_load_seconds": round(duckdb_seconds, 4),
        "total_seconds": round(calamine_seconds + duckdb_seconds, 4),
        "rows_ingested": rows_ingested,
        "cells_sanitized": report.cells_cleaned,
        "anomalies": report.to_dict(),
        "alerts_detected": int(alerts),
    }
    return conn, ingestion_report


def run_category_summary(conn: duckdb.DuckDBPyConnection) -> tuple[list[str], list[tuple[Any, ...]]]:
    """Execute the per-category synthesis query (NULLIF-protected)."""
    cur = conn.execute(CATEGORY_SUMMARY_SQL)
    return [d[0] for d in cur.description], cur.fetchall()


def run_margin_alerts(conn: duckdb.DuckDBPyConnection) -> tuple[list[str], list[tuple[Any, ...]]]:
    cur = conn.execute(MARGIN_ALERTS_SQL)
    return [d[0] for d in cur.description], cur.fetchall()


def nullif_probe(conn: duckdb.DuckDBPyConnection) -> Any:
    """Proof probe: division by zero must yield NULL, never an error."""
    return conn.execute("SELECT CAST(1 AS DECIMAL(18,4)) / NULLIF(CAST(0 AS DECIMAL(18,4)), 0)").fetchone()[0]
