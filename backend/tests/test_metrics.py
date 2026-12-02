"""Tests for Prometheus /metrics observability and /health metadata."""

from app import create_app
from app.database.db import db


def test_health_includes_commit_sha_and_database_status(client):
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["status"] == "healthy"
    assert payload["database"] == "connected"
    assert "commit_sha" in payload
    assert "build_time" in payload


def test_metrics_endpoint_exposes_prometheus_format_and_counts_requests(client):
    # Trigger a normal API request and a non-existent route (unmatched label)
    health_resp = client.get("/health")
    assert health_resp.status_code == 200

    missing_resp = client.get("/api/concepts/non-existent-slug-xyz-999")
    assert missing_resp.status_code == 404

    metrics_resp = client.get("/metrics", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert metrics_resp.status_code == 200
    assert "text/plain" in metrics_resp.content_type

    body = metrics_resp.get_data(as_text=True)
    assert "forge_app_up 1.0" in body
    assert "forge_db_up 1.0" in body
    assert 'forge_http_requests_total{endpoint="/health",method="GET",status_code="200"}' in body
    assert "forge_http_request_duration_seconds_bucket" in body
    assert 'forge_knowledge_entities_total{entity_type="concept"}' in body
    assert 'forge_db_query_duration_seconds_count{operation="SELECT"}' in body
    # Bounded endpoint label: concrete slug must not leak into Prometheus labels
    assert "non-existent-slug-xyz-999" not in body


def test_metrics_updates_entity_gauges_when_concept_created(client):
    create_resp = client.post(
        "/api/concepts/",
        json={
            "title": "Observability Metric Concept",
            "slug": "observability-metric-concept",
            "category": "DevOps",
            "summary": "Tracks entity counts in Prometheus.",
        },
    )
    assert create_resp.status_code == 201

    metrics_resp = client.get("/metrics", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert metrics_resp.status_code == 200
    body = metrics_resp.get_data(as_text=True)
    assert 'forge_knowledge_entities_total{entity_type="concept"} 1.0' in body


def test_metrics_blocks_external_ip_and_forwarded_header_without_token(client):
    ext_ip_resp = client.get("/metrics", environ_base={"REMOTE_ADDR": "203.0.113.10"})
    assert ext_ip_resp.status_code == 403

    proxied_ext_resp = client.get(
        "/metrics",
        headers={"X-Forwarded-For": "198.51.100.42"},
        environ_base={"REMOTE_ADDR": "172.18.0.5"},
    )
    assert proxied_ext_resp.status_code == 403

    # Internal Docker/VPC IP without external X-Forwarded-For is permitted
    docker_net_resp = client.get("/metrics", environ_base={"REMOTE_ADDR": "172.18.0.5"})
    assert docker_net_resp.status_code == 200


def test_metrics_allows_bearer_token_and_exposes_build_info_commit_sha():
    app = create_app(
        test_config={
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "SECRET_KEY": "test-secret",
            "METRICS_TOKEN": "prom-scrape-secret",
            "COMMIT_SHA": "deadbeef1234",
        }
    )
    with app.app_context():
        db.create_all()
        test_client = app.test_client()

        # External IP with wrong token is blocked
        denied = test_client.get(
            "/metrics",
            headers={"Authorization": "Bearer wrong-token"},
            environ_base={"REMOTE_ADDR": "203.0.113.10"},
        )
        assert denied.status_code == 403

        # External IP with valid token succeeds
        allowed = test_client.get(
            "/metrics",
            headers={"Authorization": "Bearer prom-scrape-secret"},
            environ_base={"REMOTE_ADDR": "203.0.113.10"},
        )
        assert allowed.status_code == 200
        body = allowed.get_data(as_text=True)
        assert 'commit_sha="deadbeef1234"' in body

        db.session.remove()
        db.drop_all()
