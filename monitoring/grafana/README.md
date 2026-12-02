# Grafana Integration Guide

## 1. Local Isolated Verification Stack

For standalone local testing (`monitoring/docker-compose.local.yml`), Grafana mounts both:
- `provisioning/datasources/prometheus.yml` (defines Prometheus datasource `uid: prometheus`)
- `provisioning/dashboards/dashboards.yml` + `dashboards/forge-overview.json`

## 2. Existing EC2 Grafana Integration (Safe Mode)

Do **not** copy `provisioning/datasources/prometheus.yml` into an existing EC2 Grafana instance—doing so will conflict with your existing default Prometheus datasource.

Instead, choose one of these safe options:

### Option A — Import via Grafana UI or API (Recommended)
1. In Grafana, open **Dashboards → Import**.
2. Upload or paste [dashboards/forge-overview.json](./dashboards/forge-overview.json).
3. Save into folder `Forge` and select your existing Prometheus datasource (`uid: prometheus` if matching, or remap cleanly during UI import).

### Option B — Provision Only the Forge Dashboard File
1. Copy `dashboards/forge-overview.json` into a dedicated subdirectory such as `/var/lib/grafana/dashboards/forge/forge-overview.json`.
2. Add a file provider pointing strictly to `/var/lib/grafana/dashboards/forge` without modifying existing providers or `datasources/`.
3. If your existing EC2 Prometheus datasource uses a UID other than `prometheus`, update `"uid": "prometheus"` inside `/var/lib/grafana/dashboards/forge/forge-overview.json` to match your existing datasource UID.
