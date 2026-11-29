"""Tests for the deterministic sanitizer (dirty financial cells)."""

from decimal import Decimal

from src.sanitizer import SanitizeReport, sanitize_date, sanitize_numeric, sanitize_text

NBSP = "\u00a0"


def test_negative_in_parentheses_french_format():
    assert sanitize_numeric(f"({NBSP}1{NBSP}250,50)") == Decimal("-1250.5000")


def test_french_comma_decimal_with_euro_symbol():
    assert sanitize_numeric(f"1{NBSP}250,50{NBSP}\u20ac") == Decimal("1250.5000")
    assert sanitize_numeric(f"\u20ac{NBSP}980,00") == Decimal("980.0000")


def test_mixed_thousand_separators():
    assert sanitize_numeric("1.250,50") == Decimal("1250.5000")  # dot = thousands
    assert sanitize_numeric("1,250.50") == Decimal("1250.5000")  # comma = thousands


def test_plain_and_float_inputs():
    assert sanitize_numeric(1250.5) == Decimal("1250.5000")
    assert sanitize_numeric(42) == Decimal("42.0000")
    assert sanitize_numeric("12,5") == Decimal("12.5000")
    assert sanitize_numeric(Decimal("7.1234")) == Decimal("7.1234")


def test_none_empty_and_garbage_never_raise():
    report = SanitizeReport()
    assert sanitize_numeric(None, report=report) is None
    assert sanitize_numeric("", report=report) is None
    assert sanitize_numeric("   ", report=report) is None
    assert sanitize_numeric("abc", report=report) is None
    assert sanitize_numeric("12a34", report=report) is None
    assert sanitize_numeric(True, report=report) is None
    # anomalies were traced, no exception raised
    assert report.anomaly_count >= 3
    assert "anomalies_sample" in report.to_dict()


def test_trailing_minus_and_plus_signs():
    assert sanitize_numeric("1250,50-") == Decimal("-1250.5000")
    assert sanitize_numeric("+980,00") == Decimal("980.0000")


def test_date_and_text_sanitizers():
    assert sanitize_date("15/01/2024") == "2024-01-15"
    assert sanitize_date("2025-12-31") == "2025-12-31"
    assert sanitize_date(None) is None
    assert sanitize_text(f"{NBSP}Regle{NBSP}") == "Regle"
    assert sanitize_text(None) is None
