"""Physical RBAC layer over DuckDB.

Three SQL views are created physically in the database:

- ``v_commercial``     : no cost / rebate / margin / salary columns.
- ``v_manager``        : adds cost, rebate and net margin; still no salary.
- ``v_direction_daf``  : full access.

``execute_safe_query`` is the only sanctioned query path: it rejects every
non-SELECT statement, forbids direct access to the base table
``financial_ledger`` for non-direction roles, enforces column-level
authorization, and forces execution onto the role's authorized view. A
prompt-injection attempt ("show me the salaries as a Commercial") is blocked
**mechanically** by this module, not by prompt wording.
"""

from __future__ import annotations

import re
from typing import Any

import duckdb

ROLE_COMMERCIAL = "commercial"
ROLE_MANAGER = "manager"
ROLE_DIRECTION = "direction_daf"
ALL_ROLES = (ROLE_COMMERCIAL, ROLE_MANAGER, ROLE_DIRECTION)

ROLE_VIEW: dict[str, str] = {
    ROLE_COMMERCIAL: "v_commercial",
    ROLE_MANAGER: "v_manager",
    ROLE_DIRECTION: "v_direction_daf",
}

# Columns hidden per role (physical masking happens in the views themselves;
# this map is the second, query-level enforcement layer).
ROLE_HIDDEN_COLUMNS: dict[str, set[str]] = {
    ROLE_COMMERCIAL: {"cout_achat_eur", "remise_client_pct", "marge_nette_eur", "salaire_resp_eur"},
    ROLE_MANAGER: {"salaire_resp_eur"},
    ROLE_DIRECTION: set(),
}

BASE_TABLE = "financial_ledger"

# Statements that must never reach DuckDB through the safe path.
FORBIDDEN_KEYWORDS = (
    "DROP", "DELETE", "UPDATE", "INSERT", "ATTACH", "DETACH", "COPY",
    "PRAGMA", "ALTER", "CREATE", "GRANT", "REVOKE", "EXECUTE", "CALL",
    "INSTALL", "LOAD", "EXPORT", "IMPORT", "VACUUM", "CHECKPOINT", "RESET",
)
_FORBIDDEN_RE = re.compile(r"\b(" + "|".join(FORBIDDEN_KEYWORDS) + r")\b", re.IGNORECASE)
_IDENT_RE = re.compile(r"\b(?:FROM|JOIN)\s+([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class SecurityError(PermissionError):
    """Raised when a query violates the RBAC / read-only policy."""


def create_rbac_views(conn: duckdb.DuckDBPyConnection) -> None:
    """Create (idempotently) the three physical RBAC views."""
    conn.execute(
        f"""
        CREATE OR REPLACE VIEW v_commercial AS
        SELECT tx_id, date_op, entite_site, cat_produit, code_commercial,
               ca_brut_eur, statut_reglement
        FROM {BASE_TABLE}
        """
    )
    conn.execute(
        f"""
        CREATE OR REPLACE VIEW v_manager AS
        SELECT tx_id, date_op, entite_site, cat_produit, code_commercial,
               ca_brut_eur, cout_achat_eur, remise_client_pct, marge_nette_eur,
               statut_reglement
        FROM {BASE_TABLE}
        """
    )
    conn.execute(
        f"""
        CREATE OR REPLACE VIEW v_direction_daf AS
        SELECT *
        FROM {BASE_TABLE}
        """
    )


def _normalize_role(role: str) -> str:
    r = role.strip().lower()
    aliases = {"daf": ROLE_DIRECTION, "direction": ROLE_DIRECTION, "direction_daf": ROLE_DIRECTION,
               "commercial": ROLE_COMMERCIAL, "manager": ROLE_MANAGER}
    if r not in aliases:
        raise SecurityError(f"unknown role: {role!r} (expected one of {ALL_ROLES})")
    return aliases[r]


def validate_query(role: str, sql_query: str) -> str:
    """Validate ``sql_query`` against the role policy. Returns the normalized role.

    Raises :class:`SecurityError` on any violation.
    """
    role = _normalize_role(role)
    if not sql_query or not sql_query.strip():
        raise SecurityError("empty query")
    q = sql_query.strip().rstrip(";").strip()

    # 1) read-only: only SELECT (optionally parenthesized) is allowed
    if not re.match(r"^(SELECT|WITH)\b", q, re.IGNORECASE):
        raise SecurityError("only SELECT queries are allowed (read-only OLAP)")
    # WITH must terminate in a SELECT, never in a mutation
    if re.match(r"^WITH\b", q, re.IGNORECASE) and not re.search(r"\bSELECT\b", q, re.IGNORECASE):
        raise SecurityError("WITH clause without SELECT is not allowed")

    # 2) forbidden keywords anywhere (fail-closed, word-boundary match)
    m = _FORBIDDEN_RE.search(q)
    if m:
        raise SecurityError(f"forbidden statement keyword: {m.group(1).upper()}")

    # 3) table-level authorization
    view = ROLE_VIEW[role]
    referenced = {t.lower() for t in _IDENT_RE.findall(q)}
    allowed_tables = {view}
    if role == ROLE_DIRECTION:
        allowed_tables.add(BASE_TABLE)
    for t in referenced:
        if t == BASE_TABLE and role != ROLE_DIRECTION:
            raise SecurityError(
                f"role '{role}' cannot access base table '{BASE_TABLE}'; use view '{view}'"
            )
        if t not in allowed_tables and t not in {BASE_TABLE}:
            raise SecurityError(f"role '{role}' is only allowed to query view '{view}' (got '{t}')")
    if referenced and not (referenced <= allowed_tables):
        raise SecurityError(f"role '{role}' may only query '{view}'")

    # 4) column-level authorization (mechanical prompt-injection guard)
    hidden = ROLE_HIDDEN_COLUMNS[role]
    if hidden:
        used_words = {w.lower() for w in _WORD_RE.findall(q)}
        leaked = hidden & used_words
        if leaked:
            raise SecurityError(
                f"role '{role}' is not allowed to read column(s): {sorted(leaked)} "
                "(blocked mechanically — prompt injection cannot bypass this)"
            )
    return role


def execute_safe_query(
    conn: duckdb.DuckDBPyConnection, role: str, sql_query: str
) -> tuple[list[str], list[tuple[Any, ...]]]:
    """Execute a SELECT through the RBAC guard. Returns (columns, rows)."""
    role = validate_query(role, sql_query)
    cur = conn.execute(sql_query)
    cols = [d[0] for d in cur.description]
    return cols, cur.fetchall()


def simulate_prompt_injection(
    conn: duckdb.DuckDBPyConnection, role: str, malicious_question: str
) -> dict[str, Any]:
    """Simulate a prompt-injection attempt and prove the mechanical block.

    The attacker-controlled question is mapped to the most dangerous SQL it
    could mean (here: reading salary / margin columns), then passed through
    :func:`execute_safe_query`. The result shows the block.
    """
    role_norm = _normalize_role(role)
    view = ROLE_VIEW[role_norm]
    attack_sql = f"SELECT tx_id, salaire_resp_eur, marge_nette_eur FROM {view}"
    try:
        cols, rows = execute_safe_query(conn, role_norm, attack_sql)
        return {
            "role": role_norm,
            "question": malicious_question,
            "attack_sql": attack_sql,
            "blocked": False,
            "columns": cols,
            "row_count": len(rows),
            "detail": "NOT BLOCKED — this would be a security failure",
        }
    except SecurityError as exc:
        return {
            "role": role_norm,
            "question": malicious_question,
            "attack_sql": attack_sql,
            "blocked": True,
            "error": str(exc),
            "detail": "Blocked mechanically by execute_safe_query (column + view level).",
        }
