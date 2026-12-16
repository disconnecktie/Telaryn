#!/usr/bin/env bash
# Invoked only from the isolated CI fixture job after its development smoke.
set -euo pipefail
[[ "${CI:-}" == true && "${MCP_FIXTURE_APPROVED:-}" == yes ]]
[[ "${MCP_FIXTURE_ISSUER:-}" == https://mcp-test.example.test ]]
[[ "${MCP_FIXTURE_CLIENT_ID:-}" == synthetic-fixture-ci ]]
[[ "${MCP_FIXTURE_DB_PASSWORD:-}" =~ ^[a-f0-9]{64}$ ]]
[[ "${MCP_CI_LOGIN_PASSWORD:-}" =~ ^[a-f0-9]{64}$ ]]
fixture() { docker compose --env-file /dev/null -f compose.mcp-fixture.yaml "$@"; }
sql() { fixture exec -T mcp-fixture-db psql -X -v ON_ERROR_STOP=1 -U mcp_fixture -d mcp_fixture "$@"; }
tls="$(mktemp -d)"
listener=telaryn-mcp-production-ci
cleanup() {
  docker rm -f "$listener" >/dev/null 2>&1 || true
  rm -rf "$tls"
}
trap cleanup EXIT
# Confirm identity before changing the disposable database's TLS config.
[[ "$(sql -Atc 'SELECT current_database() || chr(58) || current_user')" == mcp_fixture:mcp_fixture ]]
[[ "$(sql -Atc 'SELECT count(*) FROM users')" == 2 ]]
[[ "$(sql -Atc 'SELECT count(*) FROM projects')" == 3 ]]
[[ "$(sql -Atc 'SELECT count(*) FROM tickets')" == 4 ]]
openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 1 \
  -subj '/CN=Ephemeral synthetic CA' -addext 'basicConstraints=critical,CA:TRUE' \
  -keyout "$tls/ca.key" -out "$tls/ca.crt" >/dev/null 2>&1
openssl req -newkey rsa:2048 -nodes -sha256 -subj '/CN=mcp-fixture-db' \
  -keyout "$tls/server.key" -out "$tls/server.csr" >/dev/null 2>&1
printf '%s\n' 'subjectAltName=DNS:mcp-fixture-db' 'extendedKeyUsage=serverAuth' > "$tls/server.ext"
openssl x509 -req -in "$tls/server.csr" -CA "$tls/ca.crt" -CAkey "$tls/ca.key" \
  -CAcreateserial -out "$tls/server.crt" -days 1 -sha256 -extfile "$tls/server.ext" >/dev/null 2>&1
chmod 644 "$tls/ca.crt"
fixture cp "$tls/server.crt" mcp-fixture-db:/var/lib/postgresql/data/mcp-ci-server.crt
fixture cp "$tls/server.key" mcp-fixture-db:/var/lib/postgresql/data/mcp-ci-server.key
fixture exec -T -u root mcp-fixture-db sh -ec 'chown postgres:postgres /var/lib/postgresql/data/mcp-ci-server.crt /var/lib/postgresql/data/mcp-ci-server.key; chmod 600 /var/lib/postgresql/data/mcp-ci-server.key'
sql -c "ALTER SYSTEM SET ssl_cert_file = 'mcp-ci-server.crt'"
sql -c "ALTER SYSTEM SET ssl_key_file = 'mcp-ci-server.key'"
sql -c "ALTER SYSTEM SET ssl = 'on'"
fixture restart mcp-fixture-db
for attempt in $(seq 1 30); do
  if [[ "$(sql -Atc 'SHOW ssl' 2>/dev/null || true)" == on ]]; then break; fi
  sleep 1
done
[[ "$(sql -Atc 'SHOW ssl')" == on ]]
export MCP_PRODUCTION_PILOT_PAIRS="$(sql -Atc "SELECT json_build_array(json_build_array(u.id,m.workspace_id)) FROM users u JOIN workspace_memberships m ON m.user_id=u.id WHERE u.email='mcp-fixture-owner@example.com' AND m.role='owner'")"
# Use the same DBA permissions script intended for the pilot, not the
# synthetic database owner. Only CI generates this disposable credential.
export MCP_CI_RUNTIME_PASSWORD="$(python -c 'import secrets; print(secrets.token_hex(32))')"
echo "::add-mask::$MCP_CI_RUNTIME_PASSWORD"
fixture exec -T -e MCP_CI_RUNTIME_PASSWORD mcp-fixture-db psql -X -v ON_ERROR_STOP=1 -U mcp_fixture -d mcp_fixture <<'SQL'
\getenv runtime_password MCP_CI_RUNTIME_PASSWORD
CREATE ROLE telaryn_mcp_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD :'runtime_password';
SQL
sql --single-transaction < app/db/mcp_runtime_permissions.sql
export DATABASE_URL="postgresql+psycopg://telaryn_mcp_runtime:${MCP_CI_RUNTIME_PASSWORD}@mcp-fixture-db:5432/mcp_fixture?sslmode=verify-full&sslrootcert=/tmp/mcp-ci-ca.crt"
# Do not print connection strings, secrets, or container environment.
fixture run -d --no-deps --name "$listener" \
  -v "$tls/ca.crt:/tmp/mcp-ci-ca.crt:ro" \
  -e DATABASE_URL -e MCP_PRODUCTION_PILOT_PAIRS \
  -e ENVIRONMENT=production -e MCP_PRODUCTION_ENABLED=true \
  -e MCP_PRODUCTION_MAINTENANCE_ENABLED=true \
  -e MCP_PRODUCTION_ISSUER=https://mcp.example.test \
  -e MCP_PRODUCTION_CLIENT_ID=synthetic-production-ci \
  -e MCP_PRODUCTION_REDIRECT_URI=https://chatgpt.com/connector/oauth/synthetic-production-ci \
  -e ATLAS_FRONTEND_ORIGINS=https://mcp.example.test \
  -e ATLAS_SESSION_COOKIE_NAME=__Host-telaryn_mcp_session \
  -e MCP_OAUTH_DEV_ENABLED=false -e MCP_TRANSPORT_DEV_ENABLED=false \
  -e MCP_MAINTENANCE_DEV_ENABLED=false -e MCP_AUDIT_RETENTION_DEV_ENABLED=false \
  -e MCP_OAUTH_ISSUER= -e MCP_OAUTH_CLIENT_ID= -e MCP_OAUTH_REDIRECT_URI= \
  mcp-fixture python -m app.mcp_production
# Simulate a tunnel sidecar in the same network namespace. No host port is
# published, and a separate peer on the Docker network must not reach it.
docker run --rm -i --network "container:$listener" \
  -v "$PWD/tests:/smoke:ro" -e PYTHONPATH=/smoke -e MCP_CI_LOGIN_PASSWORD \
  telaryn-mcp-fixture:local python - <<'PY'
import mcp_fixture_smoke as smoke
smoke.PORT = 8000
smoke.HOST = "mcp.example.test"
smoke.ISSUER = "https://" + smoke.HOST
smoke.CLIENT = "synthetic-production-ci"
smoke.CALLBACK = "https://chatgpt.com/connector/oauth/synthetic-production-ci"
smoke.main()
PY
# Check the independent network peer after the successful sidecar request.
network="$(docker inspect --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' "$listener")"
address="$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$listener")"
[[ -n "$network" && -n "$address" ]]
docker run --rm --network "$network" telaryn-mcp-fixture:local python -c '
import socket, sys
try:
    conn = socket.create_connection((sys.argv[1], 8000), timeout=3)
except OSError:
    print("Independent network peer cannot reach production listener.")
else:
    conn.close()
    raise SystemExit("Unexpected direct-origin access.")
' "$address"
# The actual role must be unable to read or create an ordinary session,
# change content, read unrelated tables, or alter audit records.
docker run --rm -i --network "$network" -v "$tls/ca.crt:/tmp/mcp-ci-ca.crt:ro" \
  -e DATABASE_URL telaryn-mcp-fixture:local python - <<'PY'
import os
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

engine = create_engine(os.environ["DATABASE_URL"], hide_parameters=True)
with engine.connect() as conn:
    assert conn.scalar(text("SELECT current_user")) == "telaryn_mcp_runtime"
    assert conn.scalar(text("SELECT count(*) FROM auth_sessions WHERE token_hash NOT LIKE 'mcp:%'")) == 0
    assert conn.scalar(text("SELECT count(*) FROM auth_sessions WHERE token_hash LIKE 'mcp:%'")) >= 1
    conn.rollback()
    def denied(query):
        try:
            conn.execute(text(query))
        except DBAPIError as error:
            assert error.orig.sqlstate == "42501"
        else:
            raise AssertionError("Restricted database operation unexpectedly permitted.")
        finally:
            conn.rollback()
    denied("INSERT INTO auth_sessions (user_id,workspace_id,token_hash,created_at,expires_at) SELECT user_id,workspace_id,repeat('a',64),CURRENT_TIMESTAMP,CURRENT_TIMESTAMP + interval '1 minute' FROM auth_sessions LIMIT 1")
    denied("UPDATE projects SET name=name")
    denied("UPDATE tickets SET title=title")
    denied("UPDATE users SET password_hash=password_hash")
    denied("SELECT * FROM feedback_submissions")
    denied("DELETE FROM mcp_security_events")
engine.dispose()
print("Restricted database role denied ordinary session creation and content writes.")
PY
# At least one live pooled connection must be negotiated over TLS.
[[ "$(sql -Atc "SELECT count(*) FROM pg_stat_ssl s JOIN pg_stat_activity a USING(pid) WHERE s.ssl AND a.datname='mcp_fixture' AND a.usename='telaryn_mcp_runtime'")" -ge 1 ]]
[[ "$(sql -Atc "SELECT count(*) FROM mcp_grants WHERE issuer='https://mcp.example.test' AND revoked_at IS NOT NULL")" == 1 ]]
echo 'Production-mode PostgreSQL verify-full, all eleven reads and revocation passed.'
