"""ami-local-runtime — sovereign local financial analytics engine for SMEs.

100% local stack: python-calamine (Rust, read-only Excel) + DuckDB (OLAP,
DECIMAL(18,4)) + SQLite WAL (OLTP staging queue) + Streamlit (GUI) +
optional local Ollama LLM with a deterministic offline fallback.

Zero cloud egress. Zero Windows COM. Linux/Docker compatible.
"""

__version__ = "1.0.0"
