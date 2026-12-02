# Forge DevOps Architecture & Operational Runbook

Forge implements a reproducible end-to-end DevOps delivery lifecycle designed for single-node AWS EC2 production hosting with SQLite durability, coupled backend/frontend versioned releases, automated rollback, infrastructure as code, and Prometheus/Grafana observability.

```mermaid
flowchart LR
    Dev["Developer / Git Branch"] --> GH["GitHub Repository (main / feature/*)"]
    GH --> CI["GitHub Actions CI<br/>backend-ci | frontend-ci | infra-ci"]
    CI -->|"main push only"| GHCR["GHCR Artifact Registry<br/>forge-backend:<sha> + :latest"]
    CI -->|"main push only"| Dist["forge-frontend-dist<br/>dist + forge-release.json"]
    TF["Terraform IaC<br/>networking | compute | iam"] -.->|"adopts / manages host"| EC2["AWS EC2 Host"]
    GHCR -->|"SSH deploy"| Deploy["scripts/deploy.sh<br/>flock -> backup -> migrate 001-005 -> sync frontend -> swap"]
    Dist -->|"SCP bundle"| Deploy
    Deploy --> EC2
    EC2 --> Nginx["Nginx (:80/:443)<br/>/var/www/forge + /api proxy + deny /metrics"]
    Nginx --> Flask["Forge Gunicorn/Flask (127.0.0.1:5000)<br/>/health + /metrics (--memory 512m)"]
    Flask --> SQLite["Host SQLite (/home/ubuntu/forge/data/forge.db)"]
    Prom["Existing EC2 Prometheus"] -->|"FORGE_DOCKER_NETWORK -> forge:5000/metrics"| Grafana["Existing Grafana + Forge Alerts"]
```

---

## 1. Source Control & Branch Strategy

- **Production branch**: `main` — all CI gates (`backend-ci`, `frontend-ci`, `infra-ci`) must pass before `publish-artifacts` and `deploy` execute.
- **Feature branches**: `feature/**` and pull requests execute validation only; artifact publishing and EC2 deployment are strictly gated to `github.ref == 'refs/heads/main' && github.event_name == 'push'`.
- **Line Endings & Hygiene**: `.gitattributes` enforces LF (`* text=auto eol=lf`). `.gitignore` excludes `.env`, SQLite `*.db` runtime files, `**/.terraform/`, `*.tfstate*`, `*.tfvars`, `tfplan`, `.deploy.lock`, and `forge_prom_multiproc/`.

---

## 2. Continuous Integration & Delivery (`.github/workflows/backend.yml`)

| Job | Triggers | Blocking Checks |
| :--- | :--- | :--- |
| `backend-ci` | PRs & pushes (`main`, `feature/**`) | `pip check`, full `pytest tests/ -v`, Flask initialization check, Docker build + live container `/health` SHA check, internal `/metrics` probe, and external `X-Forwarded-For` `403` verification |
| `frontend-ci` | PRs & pushes | `npm ci`, `npm run lint` (`oxlint`), `npm run build` (`vite build`), `forge-release.json` commit stamping, `npm audit --omit=dev --audit-level=high`, and `forge-frontend-dist` artifact upload on `main` |
| `infra-ci` | PRs & pushes | `terraform fmt -check -recursive`, `terraform init -backend=false`, `terraform validate`, `bash -n scripts/deploy.sh`, Grafana JSON validation, Nginx `/metrics` deny verification, and `scripts/test_deployment_safety_scenarios.py` |
| `publish-artifacts` | `main` push only (after CI) | Logs in with `secrets.GITHUB_TOKEN` (`packages: write`) and pushes `ghcr.io/<owner>/<repo>/forge-backend:<git-sha>` and `:latest` |
| `deploy` | `main` push only (after publish) | Downloads `forge-frontend-dist` for the workflow run, asserts `forge-release.json` matches `github.sha`, transfers via `appleboy/scp-action` to EC2 staging, runs `./scripts/deploy.sh` over SSH with `FORGE_IMAGE_TAG=<git-sha>`, and writes `GITHUB_STEP_SUMMARY` |

---

## 3. Private GHCR Authentication & Credential Rotation

`GITHUB_TOKEN` in GitHub Actions only authenticates the GitHub-hosted runner, not the remote EC2 instance. For **private** GHCR repositories/packages:

1. Create a fine-grained GitHub Personal Access Token (or service-account PAT) scoped strictly to `read:packages` only.
2. Add GitHub Actions repository secrets:
   - `GHCR_READ_TOKEN`: the `read:packages` token.
   - `GHCR_READ_USERNAME`: GitHub username owning the token (falls back to `github.actor` if unset).
3. `deploy.sh` isolates credentials inside a transient `0700` `mktemp -d` directory (`DOCKER_CONFIG="$TEMP_DOCKER_CONFIG"`), pipes the secret exclusively over `--password-stdin` (`>/dev/null 2>&1`), and invokes `cleanup_temp_docker_config()` immediately after `docker pull` and inside `cleanup_and_rollback()` (`EXIT`/`ERR`/`INT`/`TERM`). The EC2 user's existing `~/.docker/config.json` is never modified or logged out.
4. **Rotation**: Generate a replacement fine-grained `read:packages` PAT, update `GHCR_READ_TOKEN` in GitHub Repository Secrets, trigger a `main` deployment or verify pull cleanly, then revoke the previous PAT.

---

## 4. Infrastructure as Code (`infrastructure/terraform/`)

Modular Terraform layout (`networking`, `compute`, `iam`) designed to adopt and protect the live EC2 instance without modifying SQLite files or Docker runtime state.

- **Security Group (`modules/networking`)**: Uses configurable `security_group_name` so existing SG names match cleanly on import (`prevent_destroy = true`, `ignore_changes = [description]`). Exposes only Nginx `80`/`443`, restricted SSH `22` (`allowed_ssh_cidrs`), and restricted Grafana `3000` (`monitoring_cidrs` defaulting to `127.0.0.1/32`). Ports `5000`, `9090`, `8080`, and `9100` stay unexposed externally.
- **EC2 Compute & Root EBS (`modules/compute`)**: Parameterizes `root_volume_type` (`gp3`/`gp2`), `root_volume_size_gb`, and `root_volume_encrypted` (`true`/`false`), enforces IMDSv2 (`http_tokens = "required"`), preserves `lifecycle { prevent_destroy = true }` and `ignore_changes = [ami, associate_public_ip_address, user_data]`.
- **Adoption Checklist & Exact Import Commands**: See [infrastructure/terraform/README.md](../infrastructure/terraform/README.md) for pre-import `aws ec2 describe-*` inspection commands and exact `terraform import` targets.

---

## 5. Observability Integration (`monitoring/`)

### Backend Prometheus Metrics (`backend/app/observability/metrics.py`)

Exposed internally at `GET /metrics` (loopback/RFC1918/ULA CIDRs or `Authorization: Bearer $METRICS_TOKEN`; public IPs and external `X-Forwarded-For` return HTTP `403`):

| Metric Name | Type | Labels | Description |
| :--- | :--- | :--- | :--- |
| `forge_http_requests_total` | Counter | `method`, `endpoint`, `status_code` | Total HTTP responses (`endpoint` uses bounded Flask `url_rule.rule` or `unmatched`) |
| `forge_http_request_duration_seconds` | Histogram | `method`, `endpoint` | HTTP request latency buckets (`0.005s` to `5.0s`) |
| `forge_http_requests_in_progress` | Gauge | `method`, `endpoint` | Concurrent in-flight HTTP requests (`livesum`) |
| `forge_http_errors_total` | Counter | `method`, `endpoint`, `status_class` | Total `4xx` / `5xx` responses |
| `forge_app_up` | Gauge | — | Process liveness (`1` = up) |
| `forge_build_info` | Gauge | `application`, `version`, `environment`, `commit_sha` | Active release & Git commit SHA |
| `forge_db_up` | Gauge | — | SQLite `SELECT 1` status (`1` = connected, `0` = unreachable) |
| `forge_db_ping_duration_seconds` | Gauge | — | SQLite health check duration |
| `forge_db_query_duration_seconds` | Histogram | `operation` | SQLAlchemy query latency (`SELECT`/`INSERT`/`UPDATE`/`DELETE`/`PRAGMA`/`OTHER`) |
| `forge_knowledge_entities_total` | Gauge | `entity_type` | Live counts (`concept`, `repository`, `workspace`, `relationship`, `recommendation`) |

Gunicorn (`backend/gunicorn.conf.py`) cleans/recreates `PROMETHEUS_MULTIPROC_DIR` on `on_starting` and invokes `multiprocess.mark_process_dead(worker.pid)` in `child_exit`.

### Existing EC2 Prometheus & Grafana Integration

- **Network Binding & Scrape Topology**: `scripts/deploy.sh` binds Flask to `127.0.0.1:${PORT}:5000` (reachable by host Nginx while blocking direct internet ingress) and optionally attaches the `forge` container to `FORGE_DOCKER_NETWORK` (your existing Prometheus Docker network) so Prometheus scrapes `forge:5000/metrics` via Docker DNS.
- **Nginx Rule ([infrastructure/nginx/forge.conf](../infrastructure/nginx/forge.conf))**: Serves `/var/www/forge`, proxies `/api/` and `/health` to `127.0.0.1:5000`, and denies external `/metrics` requests with HTTP `403`.
- **Alert Rules ([monitoring/prometheus/forge-alerts.yml](../monitoring/prometheus/forge-alerts.yml))**:
  - `ForgeAppDown`, `ForgeDbUnreachable`, `ForgeHighHttp5xxRate`, `ForgeHighLatencyP95`, `ForgeContainerFrequentRestarts`, `ForgeLastDeploymentFailed`.
  - `ForgeContainerHighMemory`: Monitors `> 85%` of Docker `--memory` limit (active because `deploy.sh` defaults `FORGE_MEMORY_LIMIT=512m`).
  - `ForgeContainerHighCpu`: Triggers above `1.50` vCPU cores (`75%` sustained utilization on 2-vCPU `t3.small`; lower to `0.85` on 1-vCPU `t3.micro`).
  - `ForgeLowDiskSpace`: Scoped explicitly to `mountpoint="/"` (`< 15%` free) so small `/boot` partitions never trigger false alerts.
  - External Alertmanager receivers remain optional until webhook routing (Slack/email/PagerDuty) is desired.
- **Grafana Safe Reuse ([monitoring/grafana/README.md](../monitoring/grafana/README.md))**: Do **not** overwrite existing EC2 Grafana datasources with `datasources/prometheus.yml`; import or mount only [forge-overview.json](../monitoring/grafana/dashboards/forge-overview.json) against your existing Prometheus datasource.

---

## 6. Deployment & Rollback Runbook (`scripts/deploy.sh`)

### Required Secrets & Environment Variables

| Location | Variables |
| :--- | :--- |
| **GitHub Secrets** | `EC2_HOST`, `EC2_USERNAME`, `EC2_SSH_KEY`, plus `GHCR_READ_TOKEN` & `GHCR_READ_USERNAME` (required if GHCR image is private) |
| **GitHub Repository Variables (optional overrides)** | `FORGE_FRONTEND_DEST` (defaults `/var/www/forge`), `FORGE_DOCKER_NETWORK` (e.g., existing Prometheus network name), `FORGE_TEXTFILE_DIR` (node-exporter textfile path), `FORGE_MEMORY_LIMIT` (defaults `512m`) |
| **EC2 `backend/.env`** | `SECRET_KEY`, `DATABASE_URL=sqlite:////app/instance/forge.db`, `ENVIRONMENT=production`, optional `METRICS_TOKEN` (see [backend/.env.example](../backend/.env.example) and [.env.example](../.env.example)) |

### EC2 Host Preflight (One-Time Manual Setup)

1. Ensure deployment user can update `/var/www/forge` cleanly without `sudo` prompts during CI:
   ```bash
   sudo mkdir -p /var/www/forge && sudo chown -R "$USER":www-data /var/www/forge && chmod 755 /var/www/forge
   ```
2. Install [infrastructure/nginx/forge.conf](../infrastructure/nginx/forge.conf) (`sudo nginx -t && sudo systemctl reload nginx`).
3. Inspect existing Prometheus Docker network name (`docker network ls`) and set `FORGE_DOCKER_NETWORK` in GitHub Repository Variables.
4. Merge [monitoring/prometheus/forge-ec2-scrape-snippet.yml](../monitoring/prometheus/forge-ec2-scrape-snippet.yml) + `forge-alerts.yml` into your existing Prometheus config and reload Prometheus (`/-/reload` or SIGHUP).
5. Import [monitoring/grafana/dashboards/forge-overview.json](../monitoring/grafana/dashboards/forge-overview.json) into existing Grafana without modifying existing datasources.

### Rollback Behavior

- **Automatic Rollback**: On pre-migration, migration, frontend SHA parity, startup, `/health`, `/metrics`, or API `/api/*` verification failure:
  - Restores pre-migration SQLite snapshot if DB was upgraded in that run.
  - Restores previous frontend static bundle (`${FRONTEND_DEST}.previous.<pid>`) if swapped.
  - Stops and removes the failed `forge` container whether replacing an old container or failing on a fresh host.
  - Restores and restarts `forge-previous` -> `forge` (only when upgrading an existing container).
  - Writes `forge_deployment_status 0` and prints the Deployment Summary.
- **Manual Rollback to a Known-Good Commit SHA**:
  ```bash
  cd ~/forge
  FORGE_IMAGE="ghcr.io/<owner>/<repo>/forge-backend" \
  FORGE_IMAGE_TAG="<PREVIOUS_COMMIT_SHA>" \
  FORGE_COMMIT_SHA="<PREVIOUS_COMMIT_SHA>" \
  FORGE_DOCKER_NETWORK="<PROM_NETWORK>" \
  ./scripts/deploy.sh
  ```
  *(If rolling back across a schema change, first restore the corresponding timestamped `.db` backup from `$FORGE_DATA_DIR/backups/`.)*

---

## 7. Local Verification Commands

```bash
# 1. Backend, observability, migration & DevOps config tests
cd backend && source .venv/bin/activate && pytest tests/ -v

# 2. Frontend lint, production build & runtime security audit
cd frontend && npm run lint && npm run build && npm audit --omit=dev --audit-level=high

# 3. Terraform formatting & module validation
cd infrastructure/terraform && terraform fmt -check -recursive && terraform init -backend=false && terraform validate

# 4. Isolated live Docker deployment safety, rollback & frontend/backend parity suite (port 5055)
python3 scripts/test_deployment_safety_scenarios.py

# 5. Isolated local observability integration stack (ports 5055, 9095, 8085, 9105, 3005)
docker compose -f monitoring/docker-compose.local.yml up -d --build
# Verify /health, /metrics, Prometheus targets & alert rules, Grafana datasource & dashboard, then:
docker compose -f monitoring/docker-compose.local.yml down -v
```
