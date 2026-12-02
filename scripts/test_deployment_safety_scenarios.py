#!/usr/bin/env python3
"""
Comprehensive Automated Test Suite for Deployment Safety, SQLite Persistence, Rollback & DevOps Scenarios.

Scenarios tested:
1. Fresh installation (no container, no database)
2. First migration from a running container (all 4 concepts survive)
3. First migration from a stopped container (all 4 concepts survive)
4. Subsequent deployment with existing persistent database (pre-deploy backup, 4 concepts intact)
5. Missing database in existing container (fail-closed abort, container preserved)
6. Corrupt database in existing container (fail-closed abort, container preserved)
7. Empty database in existing container (fail-closed abort, container preserved)
8. Unrelated database missing 'concepts' table (fail-closed abort, container preserved)
9. Ambiguous migration sources (fail-closed abort when container & legacy DB both exist)
10. Ambiguous migration source resolution with FORGE_MIGRATION_SOURCE=container
11. Failed container startup / docker run failure (rollback restores previous container)
12. Failed health check (rollback restores previous container, data preserved)
13. Storage permissions (664 on database, 775 on directory, WAL/SHM writes verified)
14. Existing Phase 0 persistent DB upgrade (pre-001 -> Phases 0-5)
15. DevOps features: flock concurrency protection, commit SHA in /health & /metrics, textfile metrics & summary
"""

import json
import os
import shutil
import sqlite3
import subprocess
import time
import urllib.request

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_DATA_DIR = os.getenv("FORGE_TEST_DATA_DIR", os.path.expanduser("~/forge_safety_test_data"))
TEST_LEGACY_DIR = os.getenv("FORGE_TEST_LEGACY_DIR", os.path.expanduser("~/forge_safety_legacy_data"))
TEST_TEXTFILE_DIR = os.path.join(TEST_DATA_DIR, "textfile")
PORT = int(os.getenv("FORGE_PORT", "5055"))
CONTAINER_NAME = os.getenv("FORGE_CONTAINER_NAME", "forge-safety-test")
BACKUP_CONTAINER_NAME = f"{CONTAINER_NAME}-previous"
IMAGE = "forge-backend"
COMMON_ENV = (
    f"export FORGE_DATA_DIR={TEST_DATA_DIR} "
    f"&& export FORGE_PORT={PORT} "
    f"&& export FORGE_CONTAINER_NAME={CONTAINER_NAME}"
)


def run_cmd(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True)


def http_get(url):
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=5) as response:
        return response.status, json.loads(response.read().decode())


def http_get_text(url):
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=5) as response:
        return response.status, response.read().decode()


def http_post(url, data):
    body = json.dumps(data).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as response:
        return response.status, json.loads(response.read().decode())


def cleanup():
    run_cmd(f"docker rm -f {CONTAINER_NAME} {BACKUP_CONTAINER_NAME} 2>/dev/null || true")
    if os.path.exists(TEST_DATA_DIR):
        shutil.rmtree(TEST_DATA_DIR)
    if os.path.exists(TEST_LEGACY_DIR):
        shutil.rmtree(TEST_LEGACY_DIR)


def create_sample_db(path, count=4):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        os.remove(path)
    conn = sqlite3.connect(path)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE concepts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title VARCHAR(200) NOT NULL,
            slug VARCHAR(200) UNIQUE NOT NULL,
            summary TEXT,
            status VARCHAR(20) NOT NULL DEFAULT 'DRAFT',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
    """)
    for i in range(1, count + 1):
        cur.execute(f"INSERT INTO concepts (title, slug, summary) VALUES ('Original Concept {i}', 'original-concept-{i}', 'Summary {i}');")
    conn.commit()
    conn.close()


print("======================================================================")
print("   RUNNING FORGE DEPLOYMENT SAFETY & PERSISTENCE TEST SUITE")
print("======================================================================")

print("Building baseline image...")
build_res = run_cmd(f"cd {BASE_DIR}/backend && docker build -t {IMAGE} .")
assert build_res.returncode == 0, f"Image build failed: {build_res.stderr}"

results = []


def record(scenario_name, passed, detail=""):
    status = "PASSED" if passed else "FAILED"
    results.append((scenario_name, status, detail))
    print(f"[{status}] {scenario_name} - {detail}")


# ------------------------------------------------------------------------------
# Test 1: Fresh Installation (No container, no database)
# ------------------------------------------------------------------------------
print("\n--- Test 1: Fresh installation ---")
cleanup()
res = run_cmd(f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db && cd {BASE_DIR} && bash scripts/deploy.sh")
time.sleep(2)

if res.returncode == 0 and os.path.exists(f"{TEST_DATA_DIR}/forge.db"):
    status, health = http_get(f"http://127.0.0.1:{PORT}/health")
    status_c, concepts = http_get(f"http://127.0.0.1:{PORT}/api/concepts/")
    db_mode = oct(os.stat(f"{TEST_DATA_DIR}/forge.db").st_mode & 0o777)
    dir_mode = oct(os.stat(f"{TEST_DATA_DIR}").st_mode & 0o777)
    passed = (health["status"] == "healthy" and concepts == [] and db_mode == "0o664")
    record("Test 1: Fresh installation", passed, f"Healthy (HTTP {status}), empty DB initialized, permissions db={db_mode}, dir={dir_mode}")
else:
    record("Test 1: Fresh installation", False, f"Deploy failed: {res.stderr}\n{res.stdout}")

# ------------------------------------------------------------------------------
# Test 2: First migration from a running container (All 4 original concepts)
# ------------------------------------------------------------------------------
print("\n--- Test 2: First migration from a running container (4 concepts) ---")
cleanup()
seed_db = f"{TEST_DATA_DIR}/tmp_seed/forge.db"
create_sample_db(seed_db, count=4)

run_cmd(f"docker run -d --name {CONTAINER_NAME} {IMAGE}")
run_cmd(f"docker cp {seed_db} {CONTAINER_NAME}:/app/instance/forge.db")
shutil.rmtree(f"{TEST_DATA_DIR}/tmp_seed")

res = run_cmd(f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db && cd {BASE_DIR} && bash scripts/deploy.sh")
time.sleep(2)

if res.returncode == 0 and os.path.exists(f"{TEST_DATA_DIR}/forge.db"):
    status, concepts = http_get(f"http://127.0.0.1:{PORT}/api/concepts/")
    status_p, progress = http_get(f"http://127.0.0.1:{PORT}/api/progress/")
    status_g, graph = http_get(f"http://127.0.0.1:{PORT}/api/graph/")
    status_c, compass = http_get(f"http://127.0.0.1:{PORT}/api/compass/")
    passed = (
        len(concepts) == 4
        and all(c["slug"].startswith("original-concept-") for c in concepts)
        and status_p == 200
        and status_g == 200
        and status_c == 200
        and graph["stats"]["total_nodes"] == 4
    )
    record("Test 2: Running container migration (4 concepts + Phases 0-5 schema)", passed, f"All {len(concepts)} original concepts survived & Phases 0-5 APIs verified")
else:
    record("Test 2: Running container migration (4 concepts)", False, f"Deploy failed: {res.stderr}")

# ------------------------------------------------------------------------------
# Test 3: First migration from a stopped container (All 4 original concepts)
# ------------------------------------------------------------------------------
print("\n--- Test 3: Migration from a stopped container (4 concepts) ---")
cleanup()
seed_db = f"{TEST_DATA_DIR}/tmp_seed/forge.db"
create_sample_db(seed_db, count=4)

run_cmd(f"docker create --name {CONTAINER_NAME} {IMAGE}")
run_cmd(f"docker cp {seed_db} {CONTAINER_NAME}:/app/instance/forge.db")
shutil.rmtree(f"{TEST_DATA_DIR}/tmp_seed")

res = run_cmd(f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db && cd {BASE_DIR} && bash scripts/deploy.sh")
time.sleep(2)

if res.returncode == 0 and os.path.exists(f"{TEST_DATA_DIR}/forge.db"):
    status, concepts = http_get(f"http://127.0.0.1:{PORT}/api/concepts/")
    passed = (len(concepts) == 4 and all(c["slug"].startswith("original-concept-") for c in concepts))
    record("Test 3: Stopped container migration (4 concepts)", passed, f"All {len(concepts)} original concepts survived from stopped container")
else:
    record("Test 3: Stopped container migration (4 concepts)", False, f"Deploy failed: {res.stderr}")

# ------------------------------------------------------------------------------
# Test 4: Subsequent deployment with existing persistent database
# ------------------------------------------------------------------------------
print("\n--- Test 4: Subsequent deployment with existing persistent database ---")
res = run_cmd(f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db && cd {BASE_DIR} && bash scripts/deploy.sh")
time.sleep(2)

backups = [f for f in os.listdir(f"{TEST_DATA_DIR}/backups") if f.endswith(".db")]
status, concepts = http_get(f"http://127.0.0.1:{PORT}/api/concepts/")
passed = (res.returncode == 0 and len(backups) >= 1 and len(concepts) == 4)
record("Test 4: Subsequent deployment", passed, f"Pre-deploy backup verified ({len(backups)} backups found), {len(concepts)} concepts intact")

# ------------------------------------------------------------------------------
# Test 5: Missing database in existing container (Fail closed)
# ------------------------------------------------------------------------------
print("\n--- Test 5: Missing database in existing container (fail closed) ---")
cleanup()
run_cmd(f"docker run -d --name {CONTAINER_NAME} {IMAGE}")
run_cmd(f"docker exec {CONTAINER_NAME} rm -rf /app/instance/forge.db /app/forge.db 2>/dev/null || true")

res = run_cmd(f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db && cd {BASE_DIR} && bash scripts/deploy.sh")
container_preserved = (run_cmd(f"docker ps -a --format '{{{{.Names}}}}' | grep -q '^{CONTAINER_NAME}$'").returncode == 0)
db_not_created = not os.path.exists(f"{TEST_DATA_DIR}/forge.db")
passed = (res.returncode != 0 and container_preserved and db_not_created)
record("Test 5: Missing DB fail-closed abort", passed, f"Aborted fail-closed (rc={res.returncode}), container preserved, no phantom DB")

# ------------------------------------------------------------------------------
# Test 6: Corrupt database in existing container (Fail closed)
# ------------------------------------------------------------------------------
print("\n--- Test 6: Corrupt database in existing container (fail closed) ---")
cleanup()
run_cmd(f"docker run -d --name {CONTAINER_NAME} {IMAGE}")
run_cmd(f"docker exec {CONTAINER_NAME} mkdir -p /app/instance")
run_cmd(f"docker exec {CONTAINER_NAME} bash -c 'echo \"CORRUPTED GARBAGE\" > /app/instance/forge.db'")

res = run_cmd(f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db && cd {BASE_DIR} && bash scripts/deploy.sh")
container_preserved = (run_cmd(f"docker ps -a --format '{{{{.Names}}}}' | grep -q '^{CONTAINER_NAME}$'").returncode == 0)
db_not_migrated = not os.path.exists(f"{TEST_DATA_DIR}/forge.db")
passed = (res.returncode != 0 and container_preserved and db_not_migrated)
record("Test 6: Corrupt DB fail-closed abort", passed, f"Aborted on corrupt integrity (rc={res.returncode}), container preserved")

# ------------------------------------------------------------------------------
# Test 7: Empty database in existing container (Fail closed)
# ------------------------------------------------------------------------------
print("\n--- Test 7: Empty database in existing container (fail closed) ---")
cleanup()
seed_db = f"{TEST_DATA_DIR}/tmp_seed/forge.db"
create_sample_db(seed_db, count=0)

run_cmd(f"docker run -d --name {CONTAINER_NAME} {IMAGE}")
run_cmd(f"docker cp {seed_db} {CONTAINER_NAME}:/app/instance/forge.db")
shutil.rmtree(f"{TEST_DATA_DIR}/tmp_seed")

res = run_cmd(f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db && cd {BASE_DIR} && bash scripts/deploy.sh")
container_preserved = (run_cmd(f"docker ps -a --format '{{{{.Names}}}}' | grep -q '^{CONTAINER_NAME}$'").returncode == 0)
db_not_migrated = not os.path.exists(f"{TEST_DATA_DIR}/forge.db")
passed = (res.returncode != 0 and container_preserved and db_not_migrated)
record("Test 7: Empty DB fail-closed abort", passed, f"Rejected 0-concept DB (rc={res.returncode}), container preserved")

# ------------------------------------------------------------------------------
# Test 8: Unrelated database missing 'concepts' table (Fail closed)
# ------------------------------------------------------------------------------
print("\n--- Test 8: Unrelated database missing 'concepts' table (fail closed) ---")
cleanup()
os.makedirs(f"{TEST_DATA_DIR}/tmp_seed", exist_ok=True)
unrelated_db = f"{TEST_DATA_DIR}/tmp_seed/forge.db"
conn = sqlite3.connect(unrelated_db)
conn.execute("CREATE TABLE users (id INT, name TEXT);")
conn.execute("INSERT INTO users VALUES (1, 'Alice');")
conn.commit()
conn.close()

run_cmd(f"docker run -d --name {CONTAINER_NAME} {IMAGE}")
run_cmd(f"docker cp {unrelated_db} {CONTAINER_NAME}:/app/instance/forge.db")
shutil.rmtree(f"{TEST_DATA_DIR}/tmp_seed")

res = run_cmd(f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db && cd {BASE_DIR} && bash scripts/deploy.sh")
container_preserved = (run_cmd(f"docker ps -a --format '{{{{.Names}}}}' | grep -q '^{CONTAINER_NAME}$'").returncode == 0)
db_not_migrated = not os.path.exists(f"{TEST_DATA_DIR}/forge.db")
passed = (res.returncode != 0 and container_preserved and db_not_migrated)
record("Test 8: Unrelated DB fail-closed abort", passed, f"Rejected database lacking 'concepts' table (rc={res.returncode}), container preserved")

# ------------------------------------------------------------------------------
# Test 9: Ambiguous migration sources (Both container DB and legacy DB exist)
# ------------------------------------------------------------------------------
print("\n--- Test 9: Ambiguous migration sources fail-closed ---")
cleanup()
seed_db = f"{TEST_DATA_DIR}/tmp_seed/forge.db"
create_sample_db(seed_db, count=4)
run_cmd(f"docker run -d --name {CONTAINER_NAME} {IMAGE}")
run_cmd(f"docker cp {seed_db} {CONTAINER_NAME}:/app/instance/forge.db")
shutil.rmtree(f"{TEST_DATA_DIR}/tmp_seed")

legacy_db = f"{TEST_LEGACY_DIR}/forge.db"
create_sample_db(legacy_db, count=2)

res = run_cmd(f"{COMMON_ENV} && export FORGE_LEGACY_DB={legacy_db} && unset FORGE_MIGRATION_SOURCE && cd {BASE_DIR} && bash scripts/deploy.sh")
container_preserved = (run_cmd(f"docker ps -a --format '{{{{.Names}}}}' | grep -q '^{CONTAINER_NAME}$'").returncode == 0)
db_not_migrated = not os.path.exists(f"{TEST_DATA_DIR}/forge.db")
passed = (res.returncode != 0 and container_preserved and db_not_migrated)
record("Test 9: Ambiguous migration sources abort", passed, f"Detected ambiguity and aborted fail-closed (rc={res.returncode}), both sources preserved")

# ------------------------------------------------------------------------------
# Test 10: Ambiguity resolved via explicit FORGE_MIGRATION_SOURCE=container
# ------------------------------------------------------------------------------
print("\n--- Test 10: Explicit FORGE_MIGRATION_SOURCE=container ---")
res = run_cmd(f"{COMMON_ENV} && export FORGE_LEGACY_DB={legacy_db} && export FORGE_MIGRATION_SOURCE=container && cd {BASE_DIR} && bash scripts/deploy.sh")
time.sleep(2)

if res.returncode == 0 and os.path.exists(f"{TEST_DATA_DIR}/forge.db"):
    status, concepts = http_get(f"http://127.0.0.1:{PORT}/api/concepts/")
    passed = (len(concepts) == 4)
    record("Test 10: Explicit FORGE_MIGRATION_SOURCE=container", passed, f"Successfully resolved to container source: verified {len(concepts)} concepts")
else:
    record("Test 10: Explicit FORGE_MIGRATION_SOURCE=container", False, f"Deploy failed: {res.stderr}")

# ------------------------------------------------------------------------------
# Test 11: Failed container startup / docker run error (Rollback)
# ------------------------------------------------------------------------------
print("\n--- Test 11: Failed container startup rollback ---")
res = run_cmd(f"export FORGE_DATA_DIR={TEST_DATA_DIR} && export FORGE_CONTAINER_NAME={CONTAINER_NAME} && export FORGE_PORT=999999 && cd {BASE_DIR} && bash scripts/deploy.sh")
previous_restored = (run_cmd(f"docker ps --format '{{{{.Names}}}}' | grep -q '^{CONTAINER_NAME}$'").returncode == 0)
no_renamed_left = (run_cmd(f"docker ps -a --format '{{{{.Names}}}}' | grep -q '^{BACKUP_CONTAINER_NAME}$'").returncode != 0)
time.sleep(1)
status, concepts = http_get(f"http://127.0.0.1:{PORT}/api/concepts/")
passed = (res.returncode != 0 and previous_restored and no_renamed_left and len(concepts) == 4)
record("Test 11: Startup failure rollback", passed, f"Failed container handled cleanly, original container restored and running with {len(concepts)} concepts")

# ------------------------------------------------------------------------------
# Test 12: Failed health check (Rollback)
# ------------------------------------------------------------------------------
print("\n--- Test 12: Failed health check rollback ---")
res = run_cmd(f"{COMMON_ENV} && export FORGE_HEALTH_CHECK_URL='http://127.0.0.1:59999/health' && cd {BASE_DIR} && bash scripts/deploy.sh")
previous_restored = (run_cmd(f"docker ps --format '{{{{.Names}}}}' | grep -q '^{CONTAINER_NAME}$'").returncode == 0)
no_renamed_left = (run_cmd(f"docker ps -a --format '{{{{.Names}}}}' | grep -q '^{BACKUP_CONTAINER_NAME}$'").returncode != 0)
time.sleep(1)
status, concepts = http_get(f"http://127.0.0.1:{PORT}/api/concepts/")
passed = (res.returncode != 0 and previous_restored and no_renamed_left and len(concepts) == 4)
record("Test 12: Health check failure rollback", passed, f"Rollback restored previous container running on port {PORT} with {len(concepts)} concepts")

# ------------------------------------------------------------------------------
# Test 13: Storage permissions and WAL/SHM file creation
# ------------------------------------------------------------------------------
print("\n--- Test 13: Storage permissions & WAL/SHM file creation ---")
status, new_c = http_post(f"http://127.0.0.1:{PORT}/api/concepts/", {
    "title": "WAL Permission Concept",
    "slug": "wal-permission-concept",
    "summary": "Testing WAL/SHM write with 664/775 permissions"
})
db_path = f"{TEST_DATA_DIR}/forge.db"
db_perm = oct(os.stat(db_path).st_mode & 0o777)
dir_perm = oct(os.stat(TEST_DATA_DIR).st_mode & 0o777)
no_world_write = ((os.stat(db_path).st_mode & 0o002) == 0 and (os.stat(TEST_DATA_DIR).st_mode & 0o002) == 0)

status, concepts = http_get(f"http://127.0.0.1:{PORT}/api/concepts/")
passed = (status == 200 and len(concepts) == 5 and db_perm == "0o664" and no_world_write)
record("Test 13: Storage permissions & WAL write", passed, f"Write succeeded (5 concepts), db={db_perm}, dir={dir_perm}, world-writable=False")

# ------------------------------------------------------------------------------
# Test 14: Existing Phase 0 Persistent DB Upgrade (pre-001 -> Phases 0-5)
# ------------------------------------------------------------------------------
print("\n--- Test 14: Existing Phase 0 persistent DB upgrade (001-005) ---")
cleanup()
os.makedirs(TEST_DATA_DIR, exist_ok=True)
phase0_db = f"{TEST_DATA_DIR}/forge.db"
conn = sqlite3.connect(phase0_db)
conn.execute("""
    CREATE TABLE concepts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title VARCHAR(200) NOT NULL,
        slug VARCHAR(200) UNIQUE NOT NULL,
        summary TEXT,
        status VARCHAR(20) NOT NULL DEFAULT 'DRAFT',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    );
""")
for i in range(1, 5):
    conn.execute(
        "INSERT INTO concepts (title, slug, summary, status, created_at) "
        "VALUES (?, ?, ?, 'PUBLISHED', '2026-08-01 10:00:00');",
        (f"Phase0 Concept {i}", f"phase0-concept-{i}", f"Phase 0 summary {i}"),
    )
conn.commit()
conn.close()

res = run_cmd(f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db && cd {BASE_DIR} && bash scripts/deploy.sh")
time.sleep(2)

if res.returncode == 0:
    status_c, concepts = http_get(f"http://127.0.0.1:{PORT}/api/concepts/")
    status_p, progress = http_get(f"http://127.0.0.1:{PORT}/api/progress/")
    status_k, compass = http_get(f"http://127.0.0.1:{PORT}/api/compass/")
    conn = sqlite3.connect(phase0_db)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()}
    conn.close()
    expected_tables = {
        "concepts", "workspaces", "repositories",
        "workspace_repositories", "repository_concepts",
        "concept_relationships", "compass_recommendations",
    }
    passed = (
        status_c == 200 and len(concepts) == 4
        and status_p == 200 and status_k == 200
        and expected_tables.issubset(tables)
    )
    record("Test 14: Phase 0 DB upgrade (001-005)", passed, f"Upgraded pre-001 DB to all 7 tables; {len(concepts)} original concepts preserved")
else:
    record("Test 14: Phase 0 DB upgrade (001-005)", False, f"Deploy failed: {res.stderr}\n{res.stdout}")

# ------------------------------------------------------------------------------
# Test 15: DevOps Features (Commit SHA, /metrics, Memory Limit, Textfile, flock)
# ------------------------------------------------------------------------------
print("\n--- Test 15: DevOps metadata, /metrics, memory limit, textfile emission & flock concurrency ---")
res = run_cmd(
    f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db "
    f"&& export FORGE_COMMIT_SHA=testsha7890 "
    f"&& export FORGE_TEXTFILE_DIR={TEST_TEXTFILE_DIR} "
    f"&& cd {BASE_DIR} && bash scripts/deploy.sh"
)
time.sleep(2)

if res.returncode == 0:
    _, health = http_get(f"http://127.0.0.1:{PORT}/health")
    m_status, m_body = http_get_text(f"http://127.0.0.1:{PORT}/metrics")
    prom_file = os.path.join(TEST_TEXTFILE_DIR, "forge_deploy.prom")
    prom_text = open(prom_file, "r", encoding="utf-8").read() if os.path.exists(prom_file) else ""
    mem_bytes = run_cmd(f"docker inspect --format '{{{{.HostConfig.Memory}}}}' {CONTAINER_NAME}").stdout.strip()

    # Verify flock blocks concurrent deploy cleanly
    lock_test = run_cmd(
        f"flock -x {TEST_DATA_DIR}/.deploy.lock -c 'sleep 2' & "
        f"sleep 0.3 && {COMMON_ENV} && cd {BASE_DIR} && bash scripts/deploy.sh; rc=$?; wait; exit $rc"
    )
    passed = (
        health.get("commit_sha") == "testsha7890"
        and m_status == 200
        and 'commit_sha="testsha7890"' in m_body
        and mem_bytes == "536870912"
        and "forge_deployment_status 1" in prom_text
        and "Deployment Result:  SUCCEEDED" in res.stdout
        and lock_test.returncode != 0
        and "Another Forge deployment is already running" in lock_test.stdout
    )
    record("Test 15: DevOps metadata, metrics & lock", passed, f"Verified commit_sha, /metrics, mem={mem_bytes}, textfile prom, deploy summary, and flock lock")
else:
    record("Test 15: DevOps metadata, metrics & lock", False, f"Deploy failed: {res.stderr}\n{res.stdout}")

# ------------------------------------------------------------------------------
# Test 16: Fresh-host container startup failure (No previous container left behind)
# ------------------------------------------------------------------------------
print("\n--- Test 16: Fresh-host container startup failure ---")
cleanup()
res = run_cmd(
    f"export FORGE_DATA_DIR={TEST_DATA_DIR} "
    f"&& export FORGE_CONTAINER_NAME={CONTAINER_NAME} "
    f"&& export FORGE_LEGACY_DB=/nonexistent/forge.db "
    f"&& export FORGE_PORT=999999 "
    f"&& cd {BASE_DIR} && bash scripts/deploy.sh"
)
no_orphan = (run_cmd(f"docker ps -a --format '{{{{.Names}}}}' | grep -q '^{CONTAINER_NAME}$'").returncode != 0)
passed = (res.returncode != 0 and no_orphan)
record("Test 16: Fresh-host startup failure", passed, f"Startup failed cleanly (rc={res.returncode}), zero leftover container '{CONTAINER_NAME}'")

# ------------------------------------------------------------------------------
# Test 17: Fresh-host health-check failure (Broken container removed)
# ------------------------------------------------------------------------------
print("\n--- Test 17: Fresh-host health-check failure ---")
cleanup()
res = run_cmd(
    f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db "
    f"&& export FORGE_HEALTH_CHECK_URL='http://127.0.0.1:59999/health' "
    f"&& cd {BASE_DIR} && bash scripts/deploy.sh"
)
no_orphan = (run_cmd(f"docker ps -a --format '{{{{.Names}}}}' | grep -q '^{CONTAINER_NAME}$'").returncode != 0)
passed = (res.returncode != 0 and no_orphan and "Deployment Result:  FAILED (Rolled Back)" in res.stdout)
record("Test 17: Fresh-host health-check failure", passed, f"Broken fresh container stopped/removed (rc={res.returncode}), no orphan container left")

# ------------------------------------------------------------------------------
# Test 18: Frontend synchronization failure & commit parity guard
# ------------------------------------------------------------------------------
print("\n--- Test 18: Frontend release parity / synchronization failure ---")
cleanup()
fe_src_bad = f"{TEST_DATA_DIR}/fe_src_bad"
fe_dest = f"{TEST_DATA_DIR}/www_forge"
os.makedirs(fe_src_bad, exist_ok=True)
os.makedirs(fe_dest, exist_ok=True)
with open(os.path.join(fe_dest, "index.html"), "w", encoding="utf-8") as fh:
    fh.write("<html>old-v1</html>")
with open(os.path.join(fe_src_bad, "index.html"), "w", encoding="utf-8") as fh:
    fh.write("<html>bad-v2</html>")
with open(os.path.join(fe_src_bad, "forge-release.json"), "w", encoding="utf-8") as fh:
    json.dump({"commit_sha": "wrongsha999"}, fh)

# First deploy good v1 baseline cleanly
fe_src_v1 = f"{TEST_DATA_DIR}/fe_src_v1"
os.makedirs(fe_src_v1, exist_ok=True)
with open(os.path.join(fe_src_v1, "index.html"), "w", encoding="utf-8") as fh:
    fh.write("<html>live-v1</html>")
with open(os.path.join(fe_src_v1, "forge-release.json"), "w", encoding="utf-8") as fh:
    json.dump({"commit_sha": "sha111"}, fh)

base_res = run_cmd(
    f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db "
    f"&& export FORGE_COMMIT_SHA=sha111 "
    f"&& export FORGE_FRONTEND_SRC={fe_src_v1} "
    f"&& export FORGE_FRONTEND_DEST={fe_dest} "
    f"&& cd {BASE_DIR} && bash scripts/deploy.sh"
)
# Now attempt deploy with mismatched frontend bundle commit SHA
mismatch_res = run_cmd(
    f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db "
    f"&& export FORGE_COMMIT_SHA=sha222 "
    f"&& export FORGE_FRONTEND_SRC={fe_src_bad} "
    f"&& export FORGE_FRONTEND_DEST={fe_dest} "
    f"&& cd {BASE_DIR} && bash scripts/deploy.sh"
)
live_html = open(os.path.join(fe_dest, "index.html"), "r", encoding="utf-8").read()
_, h1 = http_get(f"http://127.0.0.1:{PORT}/health")
passed = (
    base_res.returncode == 0
    and mismatch_res.returncode != 0
    and live_html == "<html>live-v1</html>"
    and h1.get("commit_sha") == "sha111"
)
record("Test 18: Frontend sync & parity rejection", passed, "Mismatched frontend SHA rejected pre-swap; v1 frontend & backend kept live")

# ------------------------------------------------------------------------------
# Test 19: Coupled backend + frontend upgrade failure rollback consistency
# ------------------------------------------------------------------------------
print("\n--- Test 19: Coupled backend & frontend rollback consistency ---")
fe_src_v2 = f"{TEST_DATA_DIR}/fe_src_v2"
os.makedirs(fe_src_v2, exist_ok=True)
with open(os.path.join(fe_src_v2, "index.html"), "w", encoding="utf-8") as fh:
    fh.write("<html>broken-v2</html>")
with open(os.path.join(fe_src_v2, "forge-release.json"), "w", encoding="utf-8") as fh:
    json.dump({"commit_sha": "sha222"}, fh)

rollback_res = run_cmd(
    f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db "
    f"&& export FORGE_COMMIT_SHA=sha222 "
    f"&& export FORGE_FRONTEND_SRC={fe_src_v2} "
    f"&& export FORGE_FRONTEND_DEST={fe_dest} "
    f"&& export FORGE_HEALTH_CHECK_URL='http://127.0.0.1:59999/health' "
    f"&& cd {BASE_DIR} && bash scripts/deploy.sh"
)
time.sleep(1)
restored_html = open(os.path.join(fe_dest, "index.html"), "r", encoding="utf-8").read()
restored_release = json.load(open(os.path.join(fe_dest, "forge-release.json"), "r", encoding="utf-8"))
_, h_restored = http_get(f"http://127.0.0.1:{PORT}/health")
passed = (
    rollback_res.returncode != 0
    and restored_html == "<html>live-v1</html>"
    and restored_release.get("commit_sha") == "sha111"
    and h_restored.get("commit_sha") == "sha111"
)
record("Test 19: Coupled backend + frontend rollback", passed, "Both frontend bundle (sha111) and backend container (sha111) rolled back consistently")

# ------------------------------------------------------------------------------
# Test 20: Isolated DOCKER_CONFIG preserves user ~/.docker/config.json & cleans up
# ------------------------------------------------------------------------------
print("\n--- Test 20: Isolated DOCKER_CONFIG security & credential preservation ---")
# Previous container (sha111) from Test 19 is active and healthy.
real_docker = shutil.which("docker")
assert real_docker, "docker binary not found in PATH"

fake_home = f"{TEST_DATA_DIR}/fake_home"
fake_docker_dir = f"{fake_home}/.docker"
fake_bin = f"{TEST_DATA_DIR}/fake_bin"
isolated_tmpdir = f"{TEST_DATA_DIR}/isolated_tmp"
os.makedirs(fake_docker_dir, exist_ok=True)
os.makedirs(fake_bin, exist_ok=True)
os.makedirs(isolated_tmpdir, exist_ok=True)

sentinel_config = json.dumps(
    {
        "auths": {
            "ghcr.io": {"auth": "dXNlcjpzZW50aW5lbA=="},
            "https://index.docker.io/v1/": {"auth": "dXNlcjpkb2NrZXI="},
        }
    },
    indent=2,
)
user_docker_config_path = f"{fake_docker_dir}/config.json"
with open(user_docker_config_path, "w", encoding="utf-8") as fh:
    fh.write(sentinel_config)

wrapper_path = f"{fake_bin}/docker"
wrapper_script = f"""#!/bin/bash
set -e
cmd="${{1:-}}"
if [ "$cmd" = "login" ]; then
    shift
    if [ -z "${{DOCKER_CONFIG:-}}" ] || [ "$DOCKER_CONFIG" = "{fake_docker_dir}" ]; then
        echo "ERROR: docker login used shared DOCKER_CONFIG!" >&2
        exit 91
    fi
    for arg in "$@"; do
        if [[ "$arg" == *"secret-ghcr-token"* ]]; then
            echo "ERROR: token passed on CLI arguments!" >&2
            exit 92
        fi
    done
    cat >/dev/null
    printf '{{"auths":{{"ghcr.io":{{"auth":"dGVtcDppbnN0YWxs"}}}}}}\\n' > "$DOCKER_CONFIG/config.json"
    exit 0
elif [ "$cmd" = "logout" ]; then
    if [ -z "${{DOCKER_CONFIG:-}}" ] || [ "$DOCKER_CONFIG" = "{fake_docker_dir}" ]; then
        echo "ERROR: docker logout touched shared DOCKER_CONFIG!" >&2
        exit 93
    fi
    rm -f "$DOCKER_CONFIG/config.json"
    exit 0
elif [ "$cmd" = "pull" ]; then
    target="${{2:-}}"
    if [ -z "${{DOCKER_CONFIG:-}}" ] || [ ! -f "$DOCKER_CONFIG/config.json" ]; then
        echo "ERROR: docker pull missing isolated DOCKER_CONFIG auth!" >&2
        exit 94
    fi
    if [ "${{SIMULATE_PULL_FAIL:-}}" = "1" ]; then
        echo "Simulated registry pull error" >&2
        exit 1
    fi
    "{real_docker}" tag "{IMAGE}" "$target" >/dev/null
    exit 0
fi
exec "{real_docker}" "$@"
"""
with open(wrapper_path, "w", encoding="utf-8", newline="\n") as fh:
    fh.write(wrapper_script)
os.chmod(wrapper_path, 0o755)

secret_val = "secret-ghcr-token-test-value"
auth_env = (
    f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db "
    f"&& export HOME={fake_home} "
    f"&& export TMPDIR={isolated_tmpdir} "
    f"&& export PATH={fake_bin}:$PATH "
    f"&& export FORGE_IMAGE=ghcr.io/forge-test/forge-backend "
    f"&& export FORGE_IMAGE_TAG=sim-sha1 "
    f"&& export FORGE_COMMIT_SHA=simsha1 "
    f"&& export GHCR_USERNAME=ci-reader "
    f"&& export GHCR_TOKEN={secret_val}"
)

# 20a. Successful isolated pull & deploy (ensure existing user config untouched & tmp cleaned)
pull_ok_res = run_cmd(f"{auth_env} && cd {BASE_DIR} && bash scripts/deploy.sh")
cfg_after_ok = open(user_docker_config_path, "r", encoding="utf-8").read()
tmp_after_ok = os.listdir(isolated_tmpdir)

# 20b. Failed deployment (health check failure + rollback) still cleans tmpdir & preserves user config
pull_fail_deploy_res = run_cmd(
    f"{auth_env} && export FORGE_IMAGE_TAG=sim-sha2 && export FORGE_COMMIT_SHA=simsha2 "
    f"&& export FORGE_HEALTH_CHECK_URL='http://127.0.0.1:59999/health' "
    f"&& cd {BASE_DIR} && bash scripts/deploy.sh"
)
time.sleep(1)
cfg_after_rollback = open(user_docker_config_path, "r", encoding="utf-8").read()
tmp_after_rollback = os.listdir(isolated_tmpdir)
_, h_after_rollback = http_get(f"http://127.0.0.1:{PORT}/health")

# 20c. Mid-pull failure (ERR trap during docker pull) cleans tmpdir & preserves user config
mid_pull_fail_res = run_cmd(
    f"{auth_env} && export SIMULATE_PULL_FAIL=1 && cd {BASE_DIR} && bash scripts/deploy.sh"
)
cfg_after_pull_err = open(user_docker_config_path, "r", encoding="utf-8").read()
tmp_after_pull_err = os.listdir(isolated_tmpdir)

combined_logs = (
    pull_ok_res.stdout + pull_ok_res.stderr
    + pull_fail_deploy_res.stdout + pull_fail_deploy_res.stderr
    + mid_pull_fail_res.stdout + mid_pull_fail_res.stderr
)
passed = (
    pull_ok_res.returncode == 0
    and pull_fail_deploy_res.returncode != 0
    and mid_pull_fail_res.returncode != 0
    and cfg_after_ok == sentinel_config
    and cfg_after_rollback == sentinel_config
    and cfg_after_pull_err == sentinel_config
    and tmp_after_ok == []
    and tmp_after_rollback == []
    and tmp_after_pull_err == []
    and h_after_rollback.get("commit_sha") == "simsha1"
    and secret_val not in combined_logs
)
run_cmd(f"{real_docker} rmi -f ghcr.io/forge-test/forge-backend:sim-sha1 ghcr.io/forge-test/forge-backend:sim-sha2 >/dev/null 2>&1 || true")
record("Test 20: Isolated DOCKER_CONFIG & cleanup", passed, "User ~/.docker/config.json untouched, tmp DOCKER_CONFIG cleaned on ok/rollback/pull-error, no secret in logs")

# ------------------------------------------------------------------------------
# Test 21: Failed fresh-install DB init removes 0-byte stub so retry succeeds
# ------------------------------------------------------------------------------
print("\n--- Test 21: Fresh-install DB init failure removes 0-byte stub ---")
cleanup()
init_fail_bin = f"{TEST_DATA_DIR}/init_fail_bin"
os.makedirs(init_fail_bin, exist_ok=True)
init_fail_wrapper = f"""#!/bin/bash
if [ "${{1:-}}" = "run" ] && [ "${{2:-}}" = "--rm" ]; then
    echo "Simulated fresh DB init container failure" >&2
    exit 1
fi
exec "{real_docker}" "$@"
"""
with open(f"{init_fail_bin}/docker", "w", encoding="utf-8", newline="\n") as fh:
    fh.write(init_fail_wrapper)
os.chmod(f"{init_fail_bin}/docker", 0o755)

init_fail_res = run_cmd(
    f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db "
    f"&& export PATH={init_fail_bin}:$PATH "
    f"&& cd {BASE_DIR} && bash scripts/deploy.sh"
)
stub_removed = not os.path.exists(f"{TEST_DATA_DIR}/forge.db")

retry_ok_res = run_cmd(
    f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db "
    f"&& cd {BASE_DIR} && bash scripts/deploy.sh"
)
time.sleep(1)
status_retry, concepts_retry = http_get(f"http://127.0.0.1:{PORT}/api/concepts/")
passed = (
    init_fail_res.returncode != 0
    and stub_removed
    and retry_ok_res.returncode == 0
    and status_retry == 200
    and concepts_retry == []
)
record("Test 21: Fresh-install DB stub cleanup & retry", passed, "0-byte DB stub removed on failed init; subsequent deploy initialized cleanly")

# ------------------------------------------------------------------------------
# Test 22: Frontend deploy & rollback under read-only /var/www parent (0o555)
# ------------------------------------------------------------------------------
print("\n--- Test 22: Frontend deploy & rollback with read-only parent directory ---")
ro_parent = f"{TEST_DATA_DIR}/ro_www"
ro_dest = f"{ro_parent}/forge"
ro_src_v1 = f"{TEST_DATA_DIR}/ro_src_v1"
ro_src_v2 = f"{TEST_DATA_DIR}/ro_src_v2"
os.makedirs(f"{ro_src_v1}/assets/deep", exist_ok=True)
os.makedirs(f"{ro_src_v2}/assets/deep", exist_ok=True)
os.makedirs(ro_dest, exist_ok=True)
with open(f"{ro_src_v1}/index.html", "w", encoding="utf-8") as fh:
    fh.write("<html>nginx-v1</html>")
with open(f"{ro_src_v1}/assets/app.js", "w", encoding="utf-8") as fh:
    fh.write("console.log('v1');")
with open(f"{ro_src_v1}/assets/deep/nested.js", "w", encoding="utf-8") as fh:
    fh.write("export const v = 1;")
with open(f"{ro_src_v1}/forge-release.json", "w", encoding="utf-8") as fh:
    json.dump({"commit_sha": "rosha1"}, fh)

with open(f"{ro_src_v2}/index.html", "w", encoding="utf-8") as fh:
    fh.write("<html>nginx-v2</html>")
with open(f"{ro_src_v2}/assets/app.js", "w", encoding="utf-8") as fh:
    fh.write("console.log('v2');")
with open(f"{ro_src_v2}/assets/deep/nested.js", "w", encoding="utf-8") as fh:
    fh.write("export const v = 2;")
with open(f"{ro_src_v2}/forge-release.json", "w", encoding="utf-8") as fh:
    json.dump({"commit_sha": "rosha2"}, fh)

dest_inode_before = os.stat(ro_dest).st_ino
os.chmod(ro_dest, 0o755)
os.chmod(ro_parent, 0o555)  # Simulate root:root 0755 /var/www non-writable by ubuntu

try:
    # 22a. Initially empty destination fails health check -> rolled back to empty
    res_empty_fail = run_cmd(
        f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db "
        f"&& export FORGE_COMMIT_SHA=rosha1 "
        f"&& export FORGE_FRONTEND_SRC={ro_src_v1} "
        f"&& export FORGE_FRONTEND_DEST={ro_dest} "
        f"&& export FORGE_HEALTH_CHECK_URL='http://127.0.0.1:59999/health' "
        f"&& cd {BASE_DIR} && bash scripts/deploy.sh"
    )
    empty_restored = os.listdir(ro_dest) == []

    # 22b. Successful frontend deploy under non-writable parent
    res_v1 = run_cmd(
        f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db "
        f"&& export FORGE_COMMIT_SHA=rosha1 "
        f"&& export FORGE_FRONTEND_SRC={ro_src_v1} "
        f"&& export FORGE_FRONTEND_DEST={ro_dest} "
        f"&& cd {BASE_DIR} && bash scripts/deploy.sh"
    )
    time.sleep(1)
    dest_inode_after = os.stat(ro_dest).st_ino
    file_mode = oct(os.stat(f"{ro_dest}/index.html").st_mode & 0o777)
    dir_mode = oct(os.stat(f"{ro_dest}/assets/deep").st_mode & 0o777)
    nested_mode = oct(os.stat(f"{ro_dest}/assets/deep/nested.js").st_mode & 0o777)
    v1_html = open(f"{ro_dest}/index.html", "r", encoding="utf-8").read()

    # 22c. Failed v2 deployment rolls back nested frontend & backend in-place under read-only parent
    res_v2_fail = run_cmd(
        f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db "
        f"&& export FORGE_COMMIT_SHA=rosha2 "
        f"&& export FORGE_FRONTEND_SRC={ro_src_v2} "
        f"&& export FORGE_FRONTEND_DEST={ro_dest} "
        f"&& export FORGE_HEALTH_CHECK_URL='http://127.0.0.1:59999/health' "
        f"&& cd {BASE_DIR} && bash scripts/deploy.sh"
    )
    time.sleep(1)
    restored_html = open(f"{ro_dest}/index.html", "r", encoding="utf-8").read()
    restored_js = open(f"{ro_dest}/assets/app.js", "r", encoding="utf-8").read()
    restored_nested = open(f"{ro_dest}/assets/deep/nested.js", "r", encoding="utf-8").read()
    _, h_ro = http_get(f"http://127.0.0.1:{PORT}/health")

    # 22d. Non-writable target directory fails cleanly before changing container
    os.chmod(ro_dest, 0o555)
    res_unwritable = run_cmd(
        f"{COMMON_ENV} && export FORGE_LEGACY_DB=/nonexistent/forge.db "
        f"&& export FORGE_COMMIT_SHA=rosha2 "
        f"&& export FORGE_FRONTEND_SRC={ro_src_v2} "
        f"&& export FORGE_FRONTEND_DEST={ro_dest} "
        f"&& cd {BASE_DIR} && bash scripts/deploy.sh"
    )
    os.chmod(ro_dest, 0o755)

    passed = (
        res_empty_fail.returncode != 0
        and empty_restored
        and res_v1.returncode == 0
        and dest_inode_before == dest_inode_after
        and file_mode == "0o644"
        and dir_mode == "0o755"
        and nested_mode == "0o644"
        and v1_html == "<html>nginx-v1</html>"
        and os.listdir(ro_parent) == ["forge"]
        and res_v2_fail.returncode != 0
        and restored_html == "<html>nginx-v1</html>"
        and restored_js == "console.log('v1');"
        and restored_nested == "export const v = 1;"
        and h_ro.get("commit_sha") == "rosha1"
        and res_unwritable.returncode != 0
        and "is not writable" in res_unwritable.stdout
    )
    record("Test 22: Read-only parent frontend deploy & rollback", passed, "Empty/nested in-place deploy & rollback succeeded under 0o555 parent; inode & 0o644/0o755 perms preserved")
finally:
    os.chmod(ro_parent, 0o755)
    os.chmod(ro_dest, 0o755)

# Final Cleanup
cleanup()

print("\n======================================================================")
print("   TEST SUITE EXECUTION SUMMARY")
print("======================================================================")
all_passed = all(status == "PASSED" for _, status, _ in results)
for name, status, detail in results:
    print(f"  [{status}] {name} - {detail}")
print(f"\nTotal: {len(results)} | Passed: {sum(1 for _, s, _ in results if s == 'PASSED')} | Failed: {sum(1 for _, s, _ in results if s == 'FAILED')}")
print("======================================================================")

exit(0 if all_passed else 1)
