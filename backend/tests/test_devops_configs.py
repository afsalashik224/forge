"""Validation tests for Forge DevOps configuration, IaC, Nginx, and Monitoring artifacts."""

import json
import os
import re

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _read(rel_path):
    full_path = os.path.join(ROOT_DIR, rel_path)
    assert os.path.exists(full_path), f"Missing DevOps artifact: {rel_path}"
    with open(full_path, "r", encoding="utf-8") as fh:
        return fh.read()


def test_nginx_blocks_public_metrics_and_proxies_api():
    nginx_conf = _read("infrastructure/nginx/forge.conf")
    assert "location = /metrics" in nginx_conf
    assert "deny all;" in nginx_conf
    assert "return 403;" in nginx_conf
    assert "location /api/" in nginx_conf
    assert "proxy_pass http://127.0.0.1:5000/api/;" in nginx_conf
    assert "location = /health" in nginx_conf


def test_grafana_dashboard_and_provisioning_valid():
    datasource_yml = _read("monitoring/grafana/provisioning/datasources/prometheus.yml")
    assert "type: prometheus" in datasource_yml
    assert "uid: prometheus" in datasource_yml

    dashboards_yml = _read("monitoring/grafana/provisioning/dashboards/dashboards.yml")
    assert "/var/lib/grafana/dashboards" in dashboards_yml

    dashboard_raw = _read("monitoring/grafana/dashboards/forge-overview.json")
    dashboard = json.loads(dashboard_raw)
    assert dashboard["uid"] == "forge-devops-overview"
    titles = {p["title"] for p in dashboard["panels"]}
    for required_section in (
        "Application Overview",
        "Container Monitoring (cAdvisor)",
        "Infrastructure (Node Exporter)",
        "Deployment Overview",
    ):
        assert required_section in titles

    assert "forge_build_info" in dashboard_raw
    assert "forge_deployment_status" in dashboard_raw
    assert "forge_http_requests_total" in dashboard_raw
    assert "forge_db_up" in dashboard_raw


def test_prometheus_config_and_alerts_cover_required_rules():
    prom_yml = _read("monitoring/prometheus/prometheus.yml")
    assert "forge-alerts.yml" in prom_yml
    assert "forge-backend:5000" in prom_yml
    assert "cadvisor:8080" in prom_yml
    assert "node-exporter:9100" in prom_yml

    alerts_yml = _read("monitoring/prometheus/forge-alerts.yml")
    for alert_name in (
        "ForgeAppDown",
        "ForgeDbUnreachable",
        "ForgeHighHttp5xxRate",
        "ForgeHighLatencyP95",
        "ForgeContainerHighMemory",
        "ForgeContainerHighCpu",
        "ForgeContainerFrequentRestarts",
        "ForgeLowDiskSpace",
        "ForgeLastDeploymentFailed",
    ):
        assert f"alert: {alert_name}" in alerts_yml

    assert 'mountpoint="/"' in alerts_yml
    assert "> 1.50" in alerts_yml


def test_terraform_modules_exist_and_protect_stateful_host():
    main_tf = _read("infrastructure/terraform/main.tf")
    assert 'module "networking"' in main_tf
    assert 'module "compute"' in main_tf
    assert 'module "iam"' in main_tf
    assert "security_group_name" in main_tf
    assert "root_volume_type" in main_tf
    assert "root_volume_encrypted" in main_tf

    compute_tf = _read("infrastructure/terraform/modules/compute/main.tf")
    assert "prevent_destroy = true" in compute_tf
    assert 'http_tokens                 = "required"' in compute_tf
    assert "var.root_volume_type" in compute_tf
    assert "var.root_volume_encrypted" in compute_tf

    networking_tf = _read("infrastructure/terraform/modules/networking/main.tf")
    assert "from_port   = 5000" not in networking_tf
    assert "from_port   = 9090" not in networking_tf
    assert "prevent_destroy = true" in networking_tf
    assert "coalesce(var.security_group_name" in networking_tf

    tfvars_example = _read("infrastructure/terraform/terraform.tfvars.example")
    assert "0.0.0.0/0" not in re.search(r"allowed_ssh_cidrs\s*=.*", tfvars_example).group(0)
    assert "security_group_name" in tfvars_example
    assert "root_volume_type" in tfvars_example
    assert "root_volume_encrypted" in tfvars_example


def test_deploy_script_supports_lock_image_version_metrics_and_summary():
    deploy_sh = _read("scripts/deploy.sh")
    assert "flock -n" in deploy_sh
    assert "FORGE_IMAGE" in deploy_sh
    assert "FORGE_IMAGE_TAG" in deploy_sh
    assert "FORGE_COMMIT_SHA" in deploy_sh
    assert "FORGE_FRONTEND_RELEASE" in deploy_sh
    assert "FORGE_MEMORY_LIMIT" in deploy_sh
    assert "GHCR_TOKEN_FILE" in deploy_sh
    assert 'DOCKER_CONFIG="$TEMP_DOCKER_CONFIG"' in deploy_sh
    assert "cleanup_temp_docker_config" in deploy_sh
    assert "docker logout ghcr.io" in deploy_sh
    assert "FRESH_DB_PRECREATED" in deploy_sh
    assert "FRONTEND_WORK_DIR" in deploy_sh
    assert 'mkdir -p "$(dirname "$FRONTEND_DEST")"' not in deploy_sh
    assert '[ ! -s "$DATA_DIR/forge.db" ]' in deploy_sh
    assert 'if [ "$CONTAINER_SWAPPED" = true ] || [ "$NEW_CONTAINER_STARTED" = true ];' in deploy_sh
    assert "METRICS_CHECK_URL" in deploy_sh
    assert "emit_deploy_metrics" in deploy_sh
    assert "print_deploy_summary" in deploy_sh
    assert "cleanup_and_rollback" in deploy_sh


def test_ci_cd_workflow_gates_publish_and_deploy_to_main_only():
    workflow = _read(".github/workflows/backend.yml")
    for job_id in ("backend-ci:", "frontend-ci:", "infra-ci:", "publish-artifacts:", "deploy:"):
        assert job_id in workflow
    assert workflow.count("github.ref == 'refs/heads/main' && github.event_name == 'push'") >= 2
    assert "ghcr.io" in workflow
    assert "${{ github.sha }}" in workflow
    assert "forge-frontend-dist" in workflow
    assert "forge-release.json" in workflow
    assert "actions/download-artifact@v4" in workflow
    assert "appleboy/scp-action@v1.0.0" in workflow
    assert "GHCR_READ_TOKEN" in workflow
    assert "GITHUB_STEP_SUMMARY" in workflow
    assert "cancel-in-progress: ${{ github.ref != 'refs/heads/main' }}" in workflow
    assert "git pull origin main" not in workflow
    assert 'git cat-file -e "${FORGE_COMMIT_SHA}^{commit}"' in workflow
    assert 'git checkout -B main "$FORGE_COMMIT_SHA"' in workflow
    assert 'test "$(git rev-parse HEAD)" = "$FORGE_COMMIT_SHA"' in workflow
    assert "npm run lint" in workflow
    assert "npm run build" in workflow
    assert "terraform validate" in workflow
