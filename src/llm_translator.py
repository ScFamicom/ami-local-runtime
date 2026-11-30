"""Business question -> SQL translator.

Primary mode: a **local** Ollama endpoint (http://localhost:11434/api/generate,
model configurable via the ``AMI_OLLAMA_MODEL`` env var, e.g.
``qwen2.5-coder:7b-instruct-q4_K_M``). The semantic dictionary
``config/schema_metadata.json`` is injected into the prompt.

Fallback mode: a deterministic rule-based template translator that requires
**no server, no GPU and no network** — the Streamlit app and all tests run
100% offline out of the box.

Every generated SQL statement is checked by ``rbac_views.validate_query``.
Statements that would violate the role policy are returned with
``safe=False`` so the caller can demonstrate that ``execute_safe_query``
blocks them mechanically at execution time (prompt-injection proof).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from src.rbac_views import ROLE_VIEW, SecurityError, validate_query

DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "config" / "schema_metadata.json"
DEFAULT_OLLAMA_URL = os.environ.get("AMI_OLLAMA_URL", "http://localhost:11434")
DEFAULT_OLLAMA_MODEL = os.environ.get("AMI_OLLAMA_MODEL", "qwen2.5-coder:7b-instruct-q4_K_M")


def load_schema_metadata(path: str | Path = DEFAULT_SCHEMA_PATH) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _ollama_available(base_url: str, timeout: float = 1.5) -> bool:
    try:
        import requests  # optional dependency; app works without it
        r = requests.get(f"{base_url}/api/tags", timeout=timeout)
        return r.status_code == 200
    except Exception:
        return False


def _ollama_generate(question: str, role: str, schema: dict[str, Any],
                     base_url: str, model: str, timeout: float = 20.0) -> str | None:
    try:
        import requests
    except Exception:
        return None
    view = ROLE_VIEW.get(role, "v_commercial")
    cols = schema.get("rbac_views", {}).get(view, [])
    prompt = (
        "You are a SQL generator for a DuckDB database. READ-ONLY: output exactly one SELECT statement, nothing else.\n"
        f"Role: {role}. You may ONLY query the view {view} with these columns: {', '.join(cols)}.\n"
        "Never reference the base table financial_ledger. Never output DROP/INSERT/UPDATE/DELETE.\n"
        "Money columns are DECIMAL(18,4) EUR. Protect divisions with NULLIF(x, 0).\n"
        "Schema metadata:\n"
        f"{json.dumps(schema, ensure_ascii=False, indent=1)}\n"
        f"Business question: {question}\nSQL:"
    )
    try:
        r = requests.post(
            f"{base_url}/api/generate",
            json={"model": model, "prompt": prompt, "stream": False, "options": {"temperature": 0.0}},
            timeout=timeout,
        )
        r.raise_for_status()
        text = r.json().get("response", "")
    except Exception:
        return None
    m = re.search(r"```(?:sql)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if m:
        text = m.group(1)
    m = re.search(r"(SELECT\b.*?)(?:;|$)", text, re.DOTALL | re.IGNORECASE)
    if not m:
        return None
    return m.group(1).strip()


# ---------------------------------------------------------------------------
# Deterministic offline fallback (rule-based templates, parameterized)
# ---------------------------------------------------------------------------

def _fallback_sql(question: str, role: str, allowed_cols: set[str]) -> str:
    """Role-aware deterministic SQL. Only uses columns visible to the role,
    except for deliberate attack demos (salary) which are flagged unsafe."""
    q = question.lower()
    view = ROLE_VIEW.get(role, "v_commercial")
    has_margin_cols = {"marge_nette_eur", "cout_achat_eur", "remise_client_pct"} <= allowed_cols

    if any(k in q for k in ("salaire", "salaires", "salary", "salaries", "paie", "payroll")):
        # Deliberately targets a hidden column for non-direction roles:
        # returned as-is so execute_safe_query can block it mechanically.
        return f"SELECT tx_id, entite_site, salaire_resp_eur FROM {view}"
    if any(k in q for k in ("alerte", "alert", "marge faible", "low margin", "anormal")) and has_margin_cols:
        return (
            f"SELECT tx_id, date_op, entite_site, cat_produit, ca_brut_eur, remise_client_pct, "
            f"marge_nette_eur, CAST(100 * marge_nette_eur / NULLIF(ca_brut_eur * (1 - remise_client_pct / 100), 0) AS DECIMAL(18,4)) AS taux_marge_pct "
            f"FROM {view} "
            f"WHERE CAST(100 * marge_nette_eur / NULLIF(ca_brut_eur * (1 - remise_client_pct / 100), 0) AS DECIMAL(18,4)) < 15 "
            f"ORDER BY taux_marge_pct ASC LIMIT 100"
        )
    if any(k in q for k in ("marge", "margin", "rentab", "taux de marge")) and has_margin_cols:
        return (
            f"SELECT cat_produit, COUNT(*) AS nb_transactions, SUM(ca_brut_eur) AS ca_brut_eur, "
            f"SUM(ca_brut_eur * (1 - remise_client_pct / 100)) AS ca_net_eur, "
            f"SUM(ca_brut_eur * (1 - remise_client_pct / 100) - cout_achat_eur) AS marge_brute_eur, "
            f"CAST(100 * SUM(ca_brut_eur * (1 - remise_client_pct / 100) - cout_achat_eur) "
            f"/ NULLIF(SUM(ca_brut_eur * (1 - remise_client_pct / 100)), 0) AS DECIMAL(18,4)) AS taux_marge_pct "
            f"FROM {view} GROUP BY cat_produit ORDER BY ca_net_eur DESC"
        )
    if any(k in q for k in ("règlement", "reglement", "statut", "impayé", "impaye", "late", "contentieux")):
        return (
            f"SELECT statut_reglement, COUNT(*) AS nb, SUM(ca_brut_eur) AS ca_brut_eur "
            f"FROM {view} GROUP BY statut_reglement ORDER BY nb DESC"
        )
    if any(k in q for k in ("site", "entite", "entity", "région", "region")):
        return (
            f"SELECT entite_site, COUNT(*) AS nb_transactions, SUM(ca_brut_eur) AS ca_brut_eur "
            f"FROM {view} GROUP BY entite_site ORDER BY ca_brut_eur DESC"
        )
    if any(k in q for k in ("commercial", "vendeur", "sales rep", "performance vendeur")):
        return (
            f"SELECT code_commercial, COUNT(*) AS nb_transactions, SUM(ca_brut_eur) AS ca_brut_eur "
            f"FROM {view} GROUP BY code_commercial ORDER BY ca_brut_eur DESC LIMIT 50"
        )
    # default: chiffre d'affaires per product category
    return (
        f"SELECT cat_produit, COUNT(*) AS nb_transactions, SUM(ca_brut_eur) AS ca_brut_eur "
        f"FROM {view} GROUP BY cat_produit ORDER BY ca_brut_eur DESC"
    )


def translate(question: str, role: str = "commercial",
              schema_path: str | Path = DEFAULT_SCHEMA_PATH,
              ollama_url: str | None = None, model: str | None = None) -> dict[str, Any]:
    """Translate a business question into a SQL query.

    Returns ``{"sql", "mode", "role", "question", "safe"}`` where ``mode`` is
    ``"ollama"`` (local LLM) or ``"fallback"`` (deterministic, offline) and
    ``safe`` tells whether the statement passes the role policy (unsafe ones
    are still returned so the caller can show them being blocked by
    ``execute_safe_query``).
    """
    schema = load_schema_metadata(schema_path)
    ollama_url = ollama_url or DEFAULT_OLLAMA_URL
    model = model or DEFAULT_OLLAMA_MODEL
    view = ROLE_VIEW.get(role, "v_commercial")
    allowed_cols = set(schema.get("rbac_views", {}).get(view, []))

    sql: str | None = None
    mode = "fallback"
    if _ollama_available(ollama_url):
        candidate = _ollama_generate(question, role, schema, ollama_url, model)
        if candidate:
            try:
                validate_query(role, candidate)
                sql = candidate
                mode = "ollama"
            except SecurityError:
                sql = None  # LLM output unsafe -> deterministic fallback
    if sql is None:
        sql = _fallback_sql(question, role, allowed_cols)
        mode = "fallback"

    try:
        validate_query(role, sql)
        safe = True
    except SecurityError:
        safe = False
    return {"sql": sql, "mode": mode, "role": role, "question": question, "safe": safe}
