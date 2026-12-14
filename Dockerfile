FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    BUS_AUDIT_DATA_DIR=/app/data \
    DAGSTER_HOME=/app/.dagster

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install ".[all]" && mkdir -p /app/.dagster /app/data
COPY tests ./tests
COPY scripts ./scripts

EXPOSE 8000 8501 3000
CMD ["bus-audit", "--help"]
