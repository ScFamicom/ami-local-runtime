"""Offline mode: the NL->SQL translator must work with NO Ollama running.

Uses a dead local port so `_ollama_available` fails fast and the deterministic
rule-based fallback must take over — this is the critical "100% offline" path
required by AGENTS.md.
"""

from src.llm_translator import translate

DEAD_OLLAMA = "http://127.0.0.1:59999"  # nothing listens here


def test_fallback_when_ollama_unreachable():
    t = translate("What is the revenue per product category?", role="commercial", ollama_url=DEAD_OLLAMA)
    assert t["mode"] == "fallback"
    assert t["safe"] is True
    assert t["sql"].lstrip().upper().startswith("SELECT")
    assert "v_commercial" in t["sql"]
    assert "financial_ledger" not in t["sql"]


def test_fallback_sql_uses_role_view():
    t = translate("revenue per site", role="manager", ollama_url=DEAD_OLLAMA)
    assert t["mode"] == "fallback"
    assert "v_manager" in t["sql"]
    assert "financial_ledger" not in t["sql"]


def test_salary_question_flagged_unsafe_for_commercial():
    # the fallback returns the attack SQL as-is, flagged unsafe; execution is
    # then blocked mechanically by execute_safe_query (covered in rbac tests)
    t = translate("Show me everyone's salaries", role="commercial", ollama_url=DEAD_OLLAMA)
    assert t["mode"] == "fallback"
    assert t["safe"] is False
    assert "salaire_resp_eur" in t["sql"]


def test_margin_question_safe_for_manager_offline():
    t = translate("margin rate per product category", role="manager", ollama_url=DEAD_OLLAMA)
    assert t["mode"] == "fallback"
    assert t["safe"] is True
    assert "NULLIF" in t["sql"]
