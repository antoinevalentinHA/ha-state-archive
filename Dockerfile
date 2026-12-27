FROM python:3.15-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir ".[decrypt]"

COPY scripts/run_pipeline.sh /usr/local/bin/ha-state-pipeline
COPY scripts/watch_new_backup.sh /usr/local/bin/ha-state-watch

# Defaults of the two scripts above. The other commands ignore them.
ENV HSA_BASE_DIR=/data
ENV HSA_PIPELINE_SCRIPT=/usr/local/bin/ha-state-pipeline
ENV HSA_LOG_STDOUT=1

CMD ["ha-state-audit", "--help"]
