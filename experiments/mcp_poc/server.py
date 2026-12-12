"""TKT-137 synthetic MCP proof of concept. Local use only."""
from datetime import datetime, timezone
from threading import Lock
from typing import Annotated, TypedDict
from uuid import uuid4

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

VERSION = "0.1.0"
MAX_RECORDS = 64
Text = Annotated[str, Field(min_length=1, max_length=256)]
Key = Annotated[str, Field(min_length=1, max_length=64)]
RecordId = Annotated[str, Field(min_length=1, max_length=36)]

class PingResult(TypedDict):
    ok: bool
    server: str
    timestamp_utc: str


class ServerInfoResult(TypedDict):
    name: str
    version: str
    environment: str
    capabilities: list[str]
    production_access: bool


class EchoResult(TypedDict):
    message: str


class WriteResult(TypedDict):
    record_id: str
    created: bool


class ReadResult(TypedDict):
    record_id: str
    message: str


mcp = FastMCP(
    "Telaryn MCP POC",
    host="127.0.0.1",
    port=8765,
    stateless_http=True,
    json_response=True,
)
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                        idempotentHint=True, openWorldHint=False)

_records: dict[str, str] = {}
_keys: dict[str, str] = {}
_lock = Lock()


@mcp.tool(annotations=READ, structured_output=True)
def telaryn_ping() -> PingResult:
    """Confirm local synthetic MCP connectivity."""
    return {"ok": True, "server": "Telaryn MCP POC",
            "timestamp_utc": datetime.now(timezone.utc).isoformat()}


@mcp.tool(annotations=READ, structured_output=True)
def telaryn_server_info() -> ServerInfoResult:
    """Describe this isolated synthetic-only server."""
    return {"name": "Telaryn MCP POC", "version": VERSION,
            "environment": "local-development",
            "capabilities": ["ping", "metadata", "echo", "synthetic-write", "synthetic-read"],
            "production_access": False}


@mcp.tool(annotations=READ, structured_output=True)
def telaryn_test_echo(message: Text) -> EchoResult:
    """Echo synthetic test text, up to 256 characters. Do not send sensitive data."""
    return {"message": message}


@mcp.tool(annotations=WRITE, structured_output=True)
def telaryn_test_write(message: Text, idempotency_key: Key) -> WriteResult:
    """Create a temporary synthetic record; never use real ticket data.

    Reuse the same key and message on retry. Storage is process-local and
    shared by all local clients. Records disappear when the server stops.
    """
    with _lock:
        if idempotency_key in _keys:
            record_id = _keys[idempotency_key]
            if _records[record_id] != message:
                raise ValueError("Idempotency key already used with different content.")
            return {"record_id": record_id, "created": False}
        if len(_records) >= MAX_RECORDS:
            raise ValueError("Synthetic storage full; restart the local test server.")
        record_id = str(uuid4())
        _records[record_id] = message
        _keys[idempotency_key] = record_id
        return {"record_id": record_id, "created": True}


@mcp.tool(annotations=READ, structured_output=True)
def telaryn_test_read(record_id: RecordId) -> ReadResult:
    """Retrieve a synthetic record by its identifier."""
    with _lock:
        if record_id not in _records:
            raise ValueError("Synthetic record not found.")
        return {"record_id": record_id, "message": _records[record_id]}


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
