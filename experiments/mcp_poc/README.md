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
Neither proves ChatGPT compatibility. Local test results are pending.

## Subsequent gate

Review authentication, transport security, exposure, abuse limits, isolation
and client compatibility before any remote deployment. A synthetic HTTPS
endpoint may be considered after approval; never expose this local instance.
A real Telaryn integration must reuse authorized application services.

TKT-137: ST-002 implementation candidate only; AC-002 remains open pending
verification. ST-001 / AC-001 remain open pending authenticated and write
client feasibility. No other acceptance criteria are claimed complete.
