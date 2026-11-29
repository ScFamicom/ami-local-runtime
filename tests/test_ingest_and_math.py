"""Tests for ingestion (Calamine -> DuckDB DECIMAL(18,4)) and exact math."""

from decimal import Decimal
from pathlib import Path

import duckdb
import pytest
from openpyxl import Workbook

from src.ingest_engine import (
    LEDGER_DDL, ingest_workbook, nullif_probe, run_category_summary, run_margin_alerts,
)
from src.generate_synthetic_data import generate_rows, write_workbook, COLUMNS


@pytest.fixture(scope="session")
def small_workbook(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A small deterministic 2 000-row workbook for fast tests."""
    path = tmp_path_factory.mktemp("data") / "test_master.xlsx"
    write_workbook(generate_rows(2000, seed=42), path)
    return path


@pytest.fixture(scope="session")
def controlled_workbook(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A hand-built workbook with known values to prove exact DECIMAL math,
    NULLIF protection on CA=0 and the <15% margin alert."""
    path = tmp_path_factory.mktemp("data2") / "controlled.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "financial_ledger"
    ws.append(COLUMNS)
    # exact decimal values that would drift in IEEE-754 floats
    ws.append(["TX-1", "2024-01-10", "PME-FR-PAR", "Hardware", "COM-01",
               "10.10", "6.06", "0", "4.04", "5000.00", "Regle"])
    ws.append(["TX-2", "2024-01-11", "PME-FR-PAR", "Hardware", "COM-01",
               "20.20", "12.12", "0", "8.08", "5000.00", "Regle"])
    # CA net = 0 -> taux de marge must be NULL (NULLIF), never an error
    ws.append(["TX-3", "2024-01-12", "PME-FR-LYO", "Services", "COM-02",
               "0", "0", "0", "0", "5000.00", "En attente"])
    # margin 10% < 15% -> alert TRUE
    ws.append(["TX-4", "2024-01-13", "PME-FR-LYO", "Services", "COM-02",
               "100", "90", "0", "10", "5000.00", "Regle"])
    wb.save(path)
    return path


@pytest.fixture(scope="session")
def conn(small_workbook: Path):
    conn, report = ingest_workbook(small_workbook)
    yield conn, report
    conn.close()


def test_ingestion_report_shape(conn):
    _conn, report = conn
    assert report["rows_ingested"] == 2000
    assert report["calamine_read_seconds"] >= 0
    assert report["duckdb_load_seconds"] >= 0
    assert report["cells_sanitized"] > 0
    assert report["alerts_detected"] >= 0
    assert "anomalies" in report


def test_all_money_columns_are_decimal_18_4(conn):
    conn, _ = conn
    rows = conn.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_name='financial_ledger' ORDER BY column_name"
    ).fetchall()
    types = dict(rows)
    for col in ("ca_brut_eur", "cout_achat_eur", "remise_client_pct", "marge_nette_eur", "salaire_resp_eur"):
        assert types[col].upper().startswith("DECIMAL(18,4)"), f"{col} is {types[col]}"
    assert types["date_op"].upper() == "DATE"


def test_no_float_drift_exact_decimal(controlled_workbook: Path):
    conn, _ = ingest_workbook(controlled_workbook)
    total = conn.execute("SELECT SUM(ca_brut_eur) FROM financial_ledger WHERE tx_id IN ('TX-1','TX-2')").fetchone()[0]
    # 10.10 + 20.20 must be exactly 30.30 — impossible with IEEE-754 binary floats
    assert total == Decimal("30.3000")
    conn.close()


def test_nullif_protects_division_by_zero(conn):
    conn, _ = conn
    assert nullif_probe(conn) is None  # 1 / NULLIF(0,0) -> NULL, no exception


def test_nullif_in_category_summary(controlled_workbook: Path):
    conn, _ = ingest_workbook(controlled_workbook)
    cols, rows = run_category_summary(conn)
    by_cat = {r[0]: r for r in rows}
    # Services includes TX-3 (CA net = 0): taux_marge_pct must be a real number or NULL, never an error
    services = by_cat["Services"]
    assert services[0] == "Services"
    conn.close()


def test_margin_alert_under_15_percent(controlled_workbook: Path):
    conn, _ = ingest_workbook(controlled_workbook)
    cols, rows = run_margin_alerts(conn)
    tx_ids = {r[0] for r in rows}
    assert "TX-4" in tx_ids  # 10% margin -> alert
    assert "TX-1" not in tx_ids  # 40% margin -> no alert
    conn.close()


def test_category_summary_runs_on_2k_rows(conn):
    conn, _ = conn
    cols, rows = run_category_summary(conn)
    assert "cat_produit" in cols and "taux_marge_pct" in cols and "margin_alert" in cols
    assert len(rows) == 5  # 5 product categories
    for r in rows:
        # taux_marge_pct is NULL only if CA net == 0 (NULLIF), else a Decimal
        assert r[cols.index("taux_marge_pct")] is None or isinstance(r[cols.index("taux_marge_pct")], Decimal)
