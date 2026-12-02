"""Prometheus application observability for Forge Flask backend."""

import ipaddress
import os
import time

from flask import Response, g, jsonify, request
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    REGISTRY,
    generate_latest,
    multiprocess,
)
from sqlalchemy import event, text

from app.config.settings import Settings
from app.database.db import db


def _sanitize_endpoint():
    """Return bounded URL rule template so high-cardinality paths never explode labels."""
    if request.url_rule and request.url_rule.rule:
        return request.url_rule.rule
    return "unmatched"


_INTERNAL_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
)


def _is_internal_ip(ip_str):
    """Return True if ip_str belongs to loopback or explicit RFC1918/ULA private ranges."""
    if not ip_str:
        return False
    try:
        ip_obj = ipaddress.ip_address(ip_str.strip())
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
            ip_obj = ip_obj.ipv4_mapped
        return any(ip_obj in net for net in _INTERNAL_NETWORKS)
    except ValueError:
        return False


def _is_metrics_authorized(app):
    """
    Restrict /metrics access to internal/private callers or valid bearer token.
    Prevents external exposure via reverse proxies (e.g. public Nginx X-Forwarded-For).
    """
    allow_external = app.config.get(
        "METRICS_ALLOW_EXTERNAL",
        os.getenv("METRICS_ALLOW_EXTERNAL", "False").lower() == "true",
    )
    if allow_external:
        return True

    token = app.config.get("METRICS_TOKEN", os.getenv("METRICS_TOKEN", ""))
    if token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header == f"Bearer {token}":
            return True

    # If request came through a reverse proxy with X-Forwarded-For, verify client IP
    forwarded_for = request.headers.get("X-Forwarded-For", "")
    if forwarded_for:
        client_ip = forwarded_for.split(",")[0].strip()
        if not _is_internal_ip(client_ip):
            return False

    return _is_internal_ip(request.remote_addr)


# Application & HTTP metrics (low-cardinality labels, multiprocess-safe)
HTTP_REQUESTS_TOTAL = Counter(
    "forge_http_requests_total",
    "Total HTTP requests processed by Forge backend",
    ["method", "endpoint", "status_code"],
)

HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "forge_http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["method", "endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)

HTTP_REQUESTS_IN_PROGRESS = Gauge(
    "forge_http_requests_in_progress",
    "Active HTTP requests currently in progress",
    ["method", "endpoint"],
    multiprocess_mode="livesum",
)

HTTP_ERRORS_TOTAL = Counter(
    "forge_http_errors_total",
    "Total HTTP 4xx and 5xx error responses",
    ["method", "endpoint", "status_class"],
)

APP_UP = Gauge(
    "forge_app_up",
    "Forge backend process availability (1 = up)",
    multiprocess_mode="max",
)

BUILD_INFO = Gauge(
    "forge_build_info",
    "Forge deployed application build metadata",
    ["application", "version", "environment", "commit_sha"],
    multiprocess_mode="max",
)

DB_UP = Gauge(
    "forge_db_up",
    "SQLite database connectivity status (1 = reachable, 0 = unreachable)",
    multiprocess_mode="mostrecent",
)

DB_PING_DURATION_SECONDS = Gauge(
    "forge_db_ping_duration_seconds",
    "Latest database connectivity check duration in seconds",
    multiprocess_mode="max",
)

DB_QUERY_DURATION_SECONDS = Histogram(
    "forge_db_query_duration_seconds",
    "SQLAlchemy database query duration in seconds",
    ["operation"],
    buckets=(0.0005, 0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.5, 1.0),
)

ENTITY_COUNTS = Gauge(
    "forge_knowledge_entities_total",
    "Current count of persisted Forge knowledge entities",
    ["entity_type"],
    multiprocess_mode="max",
)


def _refresh_db_and_entity_metrics():
    """Probe SQLite availability cleanly and refresh entity count gauges."""
    start = time.perf_counter()
    try:
        db.session.execute(text("SELECT 1"))
        elapsed = time.perf_counter() - start
        DB_UP.set(1)
        DB_PING_DURATION_SECONDS.set(elapsed)
    except Exception:
        DB_UP.set(0)
        return

    # Refresh counts cleanly without failing scrape if tables are not yet initialized
    for entity_type, table_name in (
        ("concept", "concepts"),
        ("repository", "repositories"),
        ("workspace", "workspaces"),
        ("relationship", "concept_relationships"),
        ("recommendation", "compass_recommendations"),
    ):
        try:
            row = db.session.execute(text(f"SELECT COUNT(*) FROM {table_name}")).fetchone()
            ENTITY_COUNTS.labels(entity_type=entity_type).set(row[0] if row else 0)
        except Exception:
            pass


def _attach_sqlalchemy_listeners(app):
    """Measure SQL operation duration without recording SQL text or parameters."""
    with app.app_context():
        engine = db.engine
        if getattr(engine, "_forge_metrics_attached", False):
            return

        @event.listens_for(engine, "before_cursor_execute")
        def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
            conn.info.setdefault("_forge_query_start", []).append(time.perf_counter())

        @event.listens_for(engine, "after_cursor_execute")
        def after_cursor_execute(conn, cursor, statement, parameters, context, executemany):
            starts = conn.info.get("_forge_query_start")
            if not starts:
                return
            elapsed = time.perf_counter() - starts.pop()
            first_word = (statement or "").strip().split(" ", 1)[0].upper()
            op = first_word if first_word in {"SELECT", "INSERT", "UPDATE", "DELETE", "PRAGMA"} else "OTHER"
            DB_QUERY_DURATION_SECONDS.labels(operation=op).observe(elapsed)

        engine._forge_metrics_attached = True


def init_metrics(app):
    """Register Prometheus hooks and protected /metrics endpoint on Flask app."""
    metrics_enabled = app.config.get(
        "METRICS_ENABLED",
        os.getenv("METRICS_ENABLED", "True").lower() == "true",
    )
    if not metrics_enabled:
        return

    commit_sha = app.config.get("COMMIT_SHA", os.getenv("FORGE_COMMIT_SHA", Settings.COMMIT_SHA))
    APP_UP.set(1)
    BUILD_INFO.labels(
        application=Settings.APP_NAME,
        version=Settings.APP_VERSION,
        environment=Settings.ENVIRONMENT,
        commit_sha=commit_sha,
    ).set(1)

    try:
        _attach_sqlalchemy_listeners(app)
        with app.app_context():
            _refresh_db_and_entity_metrics()
    except Exception:
        pass

    @app.before_request
    def _prometheus_before_request():
        if request.path == "/metrics":
            return
        g._forge_req_start = time.perf_counter()
        endpoint = _sanitize_endpoint()
        g._forge_req_endpoint = endpoint
        HTTP_REQUESTS_IN_PROGRESS.labels(method=request.method, endpoint=endpoint).inc()

    @app.after_request
    def _prometheus_after_request(response):
        if request.path == "/metrics":
            return response

        endpoint = getattr(g, "_forge_req_endpoint", None) or _sanitize_endpoint()
        start_time = getattr(g, "_forge_req_start", None)
        if start_time is not None:
            duration = max(0.0, time.perf_counter() - start_time)
            HTTP_REQUEST_DURATION_SECONDS.labels(
                method=request.method,
                endpoint=endpoint,
            ).observe(duration)
            HTTP_REQUESTS_IN_PROGRESS.labels(
                method=request.method,
                endpoint=endpoint,
            ).dec()

        status_code = str(response.status_code)
        HTTP_REQUESTS_TOTAL.labels(
            method=request.method,
            endpoint=endpoint,
            status_code=status_code,
        ).inc()

        if 400 <= response.status_code < 500:
            HTTP_ERRORS_TOTAL.labels(
                method=request.method,
                endpoint=endpoint,
                status_class="4xx",
            ).inc()
        elif response.status_code >= 500:
            HTTP_ERRORS_TOTAL.labels(
                method=request.method,
                endpoint=endpoint,
                status_class="5xx",
            ).inc()

        return response

    @app.get("/metrics")
    def prometheus_metrics():
        if not _is_metrics_authorized(app):
            return jsonify({
                "error": "Forbidden: /metrics is restricted to internal monitoring networks.",
                "message": "Forbidden: /metrics is restricted to internal monitoring networks.",
            }), 403

        _refresh_db_and_entity_metrics()

        multiproc_dir = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
        if multiproc_dir and os.path.isdir(multiproc_dir):
            registry = CollectorRegistry()
            multiprocess.MultiProcessCollector(registry)
            payload = generate_latest(registry)
        else:
            payload = generate_latest(REGISTRY)

        return Response(payload, status=200, mimetype=CONTENT_TYPE_LATEST)
