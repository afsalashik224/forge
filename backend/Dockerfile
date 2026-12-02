FROM python:3.14-slim

ARG FORGE_COMMIT_SHA=dev
ARG FORGE_BUILD_TIME=unknown

LABEL org.opencontainers.image.title="Forge Backend" \
      org.opencontainers.image.revision="${FORGE_COMMIT_SHA}" \
      org.opencontainers.image.created="${FORGE_BUILD_TIME}"

WORKDIR /app

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV DATABASE_URL=sqlite:////app/instance/forge.db \
    FORGE_COMMIT_SHA=${FORGE_COMMIT_SHA} \
    FORGE_BUILD_TIME=${FORGE_BUILD_TIME} \
    PROMETHEUS_MULTIPROC_DIR=/tmp/forge_prom_multiproc

RUN mkdir -p /tmp/forge_prom_multiproc

VOLUME ["/app/instance"]

EXPOSE 5000

CMD ["gunicorn", "--config", "gunicorn.conf.py", "app.app:app"]
