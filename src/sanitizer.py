"""Deterministic sanitizer for 'dirty' financial cells.

Converts polluted strings produced by real-world Excel exports — French
accounting negatives in parentheses ``(1 250,50)``, French decimal commas,
euro symbols, (narrow) non-breaking spaces, mixed thousand separators — into
exact ``decimal.Decimal`` values.

The sanitizer **never raises** on dirty input: unparseable cells are counted
as anomalies and returned as ``None`` so the ingestion report can trace them.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

# Spaces that must be stripped: NBSP, narrow NBSP, thin space, regular space.
_SPACES_RE = re.compile(r"[\s\u00a0\u202f\u2009\u2007]")
_CURRENCY_RE = re.compile(r"[\u20ac$\u00a3]|EUR|USD", re.IGNORECASE)
_PARENS_RE = re.compile(r"^\((.*)\)$", re.DOTALL)

QUANTUM = Decimal("0.0001")  # DECIMAL(18,4)


@dataclass
class SanitizeReport:
    """Trace of the sanitization pass (JSON-serializable)."""

    cells_seen: int = 0
    cells_cleaned: int = 0
    anomalies: list[dict[str, Any]] = field(default_factory=list)

    def record_anomaly(self, column: str, raw: Any, reason: str) -> None:
        # keep the report bounded: store at most 1000 anomaly samples
        if len(self.anomalies) < 1000:
            self.anomalies.append({"column": column, "raw": str(raw)[:200], "reason": reason})

    @property
    def anomaly_count(self) -> int:
        return len(self.anomalies)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cells_seen": self.cells_seen,
            "cells_cleaned": self.cells_cleaned,
            "anomaly_count": len(self.anomalies),
            "anomalies_sample": self.anomalies,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)


def sanitize_numeric(value: Any, column: str = "", report: SanitizeReport | None = None) -> Decimal | None:
    """Convert a raw cell into an exact ``Decimal`` (quantized to 4 dp).

    Returns ``None`` for empty/unparseable cells (never raises).
    """
    if report is not None:
        report.cells_seen += 1
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value.quantize(QUANTUM, rounding=ROUND_HALF_UP)
    if isinstance(value, bool):
        if report is not None:
            report.record_anomaly(column, value, "boolean is not numeric")
        return None
    if isinstance(value, (int,)):
        return Decimal(value).quantize(QUANTUM, rounding=ROUND_HALF_UP)
    if isinstance(value, float):
        # str(float) gives the shortest repr that round-trips; quantize to 4dp
        d = Decimal(str(value)).quantize(QUANTUM, rounding=ROUND_HALF_UP)
        if report is not None:
            report.cells_cleaned += 1
        return d
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        negative = False
        m = _PARENS_RE.match(s)
        if m:  # French accounting negative: (1 250,50)
            negative = True
            s = m.group(1).strip()
        s = _SPACES_RE.sub("", s)
        s = _CURRENCY_RE.sub("", s)
        if not s:
            return None
        # sign handling (+/-), possibly after currency removal
        if s.startswith("-"):
            negative = True
            s = s[1:]
        elif s.startswith("+"):
            s = s[1:]
        if s.endswith("-"):  # trailing minus (some ERP exports)
            negative = True
            s = s[:-1]
        if not s:
            return None
        # Now only digits, '.', ',' may remain.
        if not re.fullmatch(r"[0-9.,]+", s):
            if report is not None:
                report.record_anomaly(column, value, "unparseable characters")
            return None
        if "." in s and "," in s:
            # the LAST separator is the decimal one (French style "1.250,50")
            if s.rfind(",") > s.rfind("."):
                s = s.replace(".", "").replace(",", ".")
            else:
                s = s.replace(",", "")
        elif "," in s:
            # comma-only: decimal comma if it appears once near the end, else thousands
            parts = s.split(",")
            if len(parts) == 2 and len(parts[1]) in (1, 2, 3, 4):
                s = s.replace(",", ".")
            else:
                s = s.replace(",", "")
        try:
            d = Decimal(s)
        except InvalidOperation:
            if report is not None:
                report.record_anomaly(column, value, "decimal parse failure")
            return None
        if negative:
            d = -d
        d = d.quantize(QUANTUM, rounding=ROUND_HALF_UP)
        if report is not None:
            report.cells_cleaned += 1
        return d
    # unknown type (datetime, etc.)
    if report is not None:
        report.record_anomaly(column, value, f"unsupported type {type(value).__name__}")
    return None


def sanitize_date(value: Any) -> str | None:
    """Normalize a date cell to ISO ``YYYY-MM-DD`` (or None)."""
    if value is None:
        return None
    if hasattr(value, "date"):  # datetime.datetime / date
        return value.date().isoformat() if hasattr(value, "date") else value.isoformat()  # type: ignore[union-attr]
    s = str(value).strip()
    # French DD/MM/YYYY
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", s)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return s
    return None


def sanitize_text(value: Any) -> str | None:
    """Normalize a text cell (strip NBSP etc.) or None."""
    if value is None:
        return None
    s = _SPACES_RE.sub(" ", str(value)).strip()
    return s or None
