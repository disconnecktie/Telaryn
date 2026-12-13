# TKT-137: local MCP proof of concept

Synthetic-only, unauthenticated, single-process experiment. No application
imports, database, real tickets, credentials, infrastructure or deployment
changes. Do not expose this server publicly, including through a tunnel.
All local clients share the same temporary store; it is not user-isolated.
Never send real data. Restart to discard records. Capacity: 64 records;
idempotency keys are retained for the lifetime of those records.

Uses the official Python MCP SDK 1.30.0 maintenance release for the
handshake-era compatibility experiment. Reevaluate the supported SDK version
before authenticated or public deployment. See https://py.sdk.modelcontextprotocol.io/v1/
and https://github.com/modelcontextprotocol/python-sdk/releases.

## Windows setup (Python 3.12+)

From the repository root:

```powershell
cd experiments/mcp_poc
python -m venv "$env:TEMP\telaryn-mcp-poc-venv"
$py = "$env:TEMP\telaryn-mcp-poc-venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt
& $py -m pytest check_mcp.py -v
& $py server.py
```

The server listens on http://127.0.0.1:8765/mcp. In a second terminal run
`npx @modelcontextprotocol/inspector`, select Streamable HTTP, enter the URL,
connect, then list tools. Do not disable Inspector's security protections.

Test ping, server_info and echo, then write with message "synthetic record"
and idempotency_key "test-001". Copy the returned record_id into test_read,
verify the message, and repeat the write with the same key and message.
The repeat must return the same identifier and created=false. A different
message with that key must return an error. Stop the server with Ctrl+C.

The explicit pytest check exercises ASGI Streamable HTTP initialization,
tool discovery, annotations, calls, structured results, validation and
write/read/replay behavior. Inspector tests the real listening socket.
Neither proves ChatGPT compatibility.

## Local verification evidence — 2026-12-12

Owner-reported verification at commit `32dad8aae8c9bbb9c9232586333d1e4b23067b19`:

- Python 3.12.0 on Windows, isolated SDK environment: 1 pytest test passed
  in 1.31 seconds; one Starlette TestClient dependency deprecation warning.
- Independent MCP Inspector connection, discovery and invocation of all five tools.
- Synthetic write/read-back and same-key replay returned the same record identifier;
  replay reported `created=false`.
- No real application data or remote endpoint involved.

PR #29 source review CI passed backend, frontend and container/migration jobs;
private history secret audit passed. Source-boundary and publication-gate jobs
reported four new experiment paths outside the explicit allowlist. The proposed
exact-path allowlist is subject to owner review; content and history scans remain
enabled. No production deployment is authorized.

## Subsequent gate

Review authentication, transport security, exposure, abuse limits, isolation
and client compatibility before any remote deployment. A synthetic HTTPS
endpoint may be considered after approval; never expose this local instance.
A real Telaryn integration must reuse authorized application services.

TKT-137: the owner has marked ST-002 and AC-002 complete for local
verification only. External authenticated connectivity remains unverified. ST-001 / AC-001 remain open pending authenticated and write
client feasibility. No other acceptance criteria are claimed complete.
