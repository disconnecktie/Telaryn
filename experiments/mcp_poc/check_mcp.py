"""Explicitly run in the isolated MCP venv; not part of root pytest discovery."""
from uuid import uuid4

from starlette.testclient import TestClient

from server import mcp


def test_streamable_http_tools():
    with TestClient(mcp.streamable_http_app(), base_url="http://127.0.0.1:8765") as client:
        headers = {"Accept": "application/json, text/event-stream"}
        counter = 0

        def rpc(method, params):
            nonlocal counter
            counter += 1
            response = client.post("/mcp", headers=headers, json={
                "jsonrpc": "2.0", "id": counter, "method": method, "params": params,
            })
            response.raise_for_status()
            payload = response.json()
            assert "error" not in payload, payload
            return payload["result"]

        init = rpc("initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "telaryn-poc-test", "version": "0.1.0"},
        })
        headers["MCP-Protocol-Version"] = init["protocolVersion"]
        response = client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "method": "notifications/initialized",
        })
        response.raise_for_status()

        tools = {t["name"]: t for t in rpc("tools/list", {})["tools"]}
        assert set(tools) == {"telaryn_ping", "telaryn_server_info", "telaryn_test_echo",
                              "telaryn_test_write", "telaryn_test_read"}
        expected_fields = {
            "telaryn_ping": {"ok", "server", "timestamp_utc"},
            "telaryn_server_info": {"name", "version", "environment", "capabilities", "production_access"},
            "telaryn_test_echo": {"message"},
            "telaryn_test_write": {"record_id", "created"},
            "telaryn_test_read": {"record_id", "message"},
        }
        for name, fields in expected_fields.items():
            schema = tools[name].get("outputSchema")
            assert schema is not None, f"{name} is missing its output schema"
            assert set(schema["properties"]) == fields, (name, schema)
            assert set(schema["required"]) == fields, (name, schema)
        assert tools["telaryn_test_write"]["annotations"]["readOnlyHint"] is False
        assert tools["telaryn_test_write"]["annotations"]["idempotentHint"] is True
        for name in tools.keys() - {"telaryn_test_write"}:
            assert tools[name]["annotations"]["readOnlyHint"] is True

        def call(name, arguments, *, error=False):
            result = rpc("tools/call", {"name": name, "arguments": arguments})
            assert bool(result.get("isError", False)) == error, result
            if error:
                return result
            assert "structuredContent" in result, (name, result)
            assert set(result["structuredContent"]) == expected_fields[name], (name, result)
            return result["structuredContent"]

        assert call("telaryn_ping", {})["ok"] is True
        assert call("telaryn_server_info", {})["production_access"] is False
        assert call("telaryn_test_echo", {"message": "synthetic"})["message"] == "synthetic"
        call("telaryn_test_echo", {"message": "x" * 257}, error=True)
        call("telaryn_test_echo", {}, error=True)
        args = {"message": "synthetic record", "idempotency_key": str(uuid4())}
        first = call("telaryn_test_write", args)
        assert first["created"] is True
        second = call("telaryn_test_write", args)
        assert second == {"record_id": first["record_id"], "created": False}
        assert call("telaryn_test_read", {"record_id": first["record_id"]})["message"] == args["message"]
        call("telaryn_test_write", {**args, "message": "different"}, error=True)
        call("telaryn_test_read", {"record_id": str(uuid4())}, error=True)
