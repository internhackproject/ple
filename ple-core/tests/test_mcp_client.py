"""Tests for the P7 taskbridge MCP client."""

import asyncio
import json

import pytest

from ple_core.taskbridge import MCPClient, MCPError


class FakeSession:
    def __init__(self, reply):
        self.reply = reply
        self.requests = []

    async def http(self, url, method, headers, body, timeout_sec=300):
        self.requests.append({
            "url": url,
            "method": method,
            "headers": headers,
            "body": json.loads(body),
            "timeout_sec": timeout_sec,
        })
        return self.reply


def make_reply(result, request_id=1, headers=None):
    return {
        "status": 200,
        "headers": headers or {},
        "body": json.dumps({
            "jsonrpc": "2.0",
            "id": request_id,
            "result": result,
        }).encode(),
        "truncated": False,
    }


def test_rpc_sends_json_rpc_request():
    session = FakeSession(make_reply({"ok": True}))
    client = MCPClient(session, "http://test-server")

    result = asyncio.run(client.rpc("tools/list", {"cursor": "abc"}))

    request = session.requests[0]["body"]

    assert request["jsonrpc"] == "2.0"
    assert request["method"] == "tools/list"
    assert request["params"] == {"cursor": "abc"}
    assert request["id"] == 1
    assert result == {"ok": True}


def test_rpc_matches_response_id():
    session = FakeSession({
        "status": 200,
        "headers": {},
        "body": json.dumps([
            {"jsonrpc": "2.0", "id": 99, "result": {"wrong": True}},
            {"jsonrpc": "2.0", "id": 1, "result": {"correct": True}},
        ]).encode(),
        "truncated": False,
    })
    client = MCPClient(session, "http://test-server")

    result = asyncio.run(client.rpc("test"))

    assert result == {"correct": True}


def test_rpc_handles_sse_response():
    session = FakeSession({
        "status": 200,
        "headers": {},
        "body": (
            b'event: message\n'
            b'data: {"jsonrpc":"2.0","id":1,"result":{"status":"ok"}}\n\n'
        ),
        "truncated": False,
    })
    client = MCPClient(session, "http://test-server")

    result = asyncio.run(client.rpc("test"))

    assert result == {"status": "ok"}


def test_rpc_records_mcp_session_id():
    session = FakeSession(
        make_reply(
            {"ok": True},
            headers={"MCP-Session-Id": "session-123"},
        )
    )
    client = MCPClient(session, "http://test-server")

    asyncio.run(client.rpc("test"))

    assert client.headers["Mcp-Session-Id"] == "session-123"


def test_rpc_raises_on_http_error():
    session = FakeSession({
        "status": 500,
        "headers": {},
        "body": b"Internal server error",
        "truncated": False,
    })
    client = MCPClient(session, "http://test-server")

    with pytest.raises(MCPError, match="HTTP 500"):
        asyncio.run(client.rpc("test"))


def test_rpc_raises_on_json_rpc_error():
    session = FakeSession({
        "status": 200,
        "headers": {},
        "body": (
            b'{"jsonrpc":"2.0","id":1,'
            b'"error":{"code":-32600,"message":"Invalid request"}}'
        ),
        "truncated": False,
    })
    client = MCPClient(session, "http://test-server")

    with pytest.raises(MCPError, match="Invalid request"):
        asyncio.run(client.rpc("test"))


def test_rpc_raises_on_truncated_response():
    session = FakeSession({
        "status": 200,
        "headers": {},
        "body": b"",
        "truncated": True,
    })
    client = MCPClient(session, "http://test-server")

    with pytest.raises(MCPError, match="larger than the protocol carries"):
        asyncio.run(client.rpc("test"))


def test_notification_has_no_request_id():
    session = FakeSession({
        "status": 202,
        "headers": {},
        "body": b"",
        "truncated": False,
    })
    client = MCPClient(session, "http://test-server")

    result = asyncio.run(
        client.rpc("notifications/initialized", notify=True)
    )

    assert result is None
    assert "id" not in session.requests[0]["body"]


def test_notification_raises_on_http_error():
    session = FakeSession({
        "status": 500,
        "headers": {},
        "body": b"Notification failed",
        "truncated": False,
    })
    client = MCPClient(session, "http://test-server")

    with pytest.raises(MCPError, match="HTTP 500"):
        asyncio.run(
            client.rpc("notifications/initialized", notify=True)
        )


def test_rpc_raises_when_response_id_is_missing():
    session = FakeSession({
        "status": 200,
        "headers": {},
        "body": b'{"jsonrpc":"2.0","id":99,"result":{"ok":true}}',
        "truncated": False,
    })
    client = MCPClient(session, "http://test-server")

    with pytest.raises(MCPError, match="no answer"):
        asyncio.run(client.rpc("test"))
