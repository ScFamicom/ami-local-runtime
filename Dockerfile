# ami-local-runtime — sovereign local financial analytics runtime
# Base image: Python 3.11 slim (Linux-only, no Windows COM / xlwings / VBA anywhere).
FROM python:3.11-slim

# Metadata
LABEL org.opencontainers.image.title="ami-local-runtime" \
      org.opencontainers.image.description="100% local sovereign financial analytics engine for SMEs (Calamine + DuckDB + SQLite WAL + Streamlit). Zero cloud egress." \
      org.opencontainers.image.licenses="MIT"

# Deterministic, non-interactive environment
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    AMI_DATA_DIR=/app/data \
    AMI_OLLAMA_URL=http://host.docker.internal:11434 \
    AMI_OLLAMA_MODEL=qwen2.5-coder:7b-instruct-q4_K_M

WORKDIR /app

# System deps (none beyond base for our pure-Python/Rust wheels; kept for clarity)
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

# Install pinned Python dependencies first for better layer caching
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy source code, config and benchmarks
COPY src/ ./src/
COPY config/ ./config/
COPY benchmarks/ ./benchmarks/
COPY tests/ ./tests/
COPY AGENTS.md README.md LICENSE ./

# Data directory is a mounted volume (see docker-compose.yml); pre-generate a
# small deterministic dataset so the container is usable immediately.
RUN mkdir -p /app/data \
    && python src/generate_synthetic_data.py --rows 2000 --output /app/data/pme_financial_master.xlsx

# Streamlit default port
EXPOSE 8501

# Healthcheck: the Streamlit server answers on /_stcore/health
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://localhost:8501/_stcore/health || exit 1

# Run the Streamlit app, bound to all interfaces inside the container only
CMD ["streamlit", "run", "src/app.py", "--server.port=8501", "--server.address=0.0.0.0", "--server.headless=true"]
