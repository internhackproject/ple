"""Tests for P7 MCP tool discovery and execution."""

import asyncio

from ple_core.tools.mcp import MCPTools


class FakeBridge:
    def __init__(self, servers=None):
        self.mcp_servers = servers or []
        self.logs = []

    async def log(self, message):
        self.logs.append(message)


class FakeMCPClient:
    def __init__(self, bridge, url):
        self.bridge = bridge
        self.url = url

    async def initialize(self):
        if "broken" in self.url:
            raise RuntimeError("Connection failed")

    async def list_tools(self):
        return [
            {
                "name": "read_document",
                "description": "Read PDF and Word documents",
                "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}},
            },
            {
                "name": "send_email",
                "description": "Send an email message",
                "inputSchema": {"type": "object"},
            },
        ]

    async def call_tool(self, name, arguments):
        return {
            "content": [{"type": "text", "text": f"Called {name}"}],
            "isError": False,
        }


def test_connect_discovers_tools(monkeypatch):
    from ple_core import taskbridge

    monkeypatch.setattr(taskbridge, "MCPClient", FakeMCPClient)

    bridge = FakeBridge([{"name": "docs", "url": "http://working-server"}])
    tools = MCPTools(bridge)

    asyncio.run(tools.connect())

    assert "docs__read_document" in tools.tools
    assert "docs__send_email" in tools.tools
    assert any("2 tools" in log for log in bridge.logs)


def test_connect_skips_server_without_url(monkeypatch):
    from ple_core import taskbridge

    monkeypatch.setattr(taskbridge, "MCPClient", FakeMCPClient)

    bridge = FakeBridge([{"name": "missing-url"}])
    tools = MCPTools(bridge)

    asyncio.run(tools.connect())

    assert tools.tools == {}


def test_connect_handles_server_failure(monkeypatch):
    from ple_core import taskbridge

    monkeypatch.setattr(taskbridge, "MCPClient", FakeMCPClient)

    bridge = FakeBridge([{"name": "broken", "url": "http://broken"}])
    tools = MCPTools(bridge)

    asyncio.run(tools.connect())

    assert tools.tools == {}
    assert any("unavailable" in log for log in bridge.logs)


def test_catalog_lists_discovered_tools():
    tools = MCPTools(FakeBridge())
    tools.tools = {
        "docs__read_document": (
            None,
            {"description": "Read PDF documents"},
        )
    }

    result = tools.catalog()

    assert "docs__read_document" in result
    assert "Read PDF documents" in result
    assert "mcp_find" in result


def test_find_returns_relevant_tools():
    tools = MCPTools(FakeBridge())
    tools.tools = {
        "docs__read_document": (
            None,
            {
                "description": "Read PDF and Word documents",
                "inputSchema": {"type": "object"},
            },
        ),
        "mail__send_email": (
            None,
            {
                "description": "Send an email message",
                "inputSchema": {"type": "object"},
            },
        ),
    }

    result = tools.find("read document")

    assert "docs__read_document" in result
    assert "parameters:" in result


def test_call_executes_discovered_tool(monkeypatch):
    from ple_core import taskbridge

    monkeypatch.setattr(taskbridge, "MCPClient", FakeMCPClient)

    bridge = FakeBridge([{"name": "docs", "url": "http://working-server"}])
    tools = MCPTools(bridge)

    async def run():
        await tools.connect()
        return await tools.call("docs__read_document", {"path": "sample.pdf"})

    result = asyncio.run(run())

    assert result == "Called read_document"


def test_call_unknown_tool():
    tools = MCPTools(FakeBridge())

    result = asyncio.run(
        tools.call("unknown__tool", {})
    )

    assert "error:" in result
    assert "mcp_find" in result


def test_call_formats_structured_content():
    class StructuredClient:
        async def call_tool(self, name, arguments):
            return {
                "content": [],
                "structuredContent": {"status": "success"},
            }

    tools = MCPTools(FakeBridge())
    tools.tools["docs__read"] = (
        StructuredClient(),
        {"name": "read"},
    )

    result = asyncio.run(tools.call("docs__read", {}))

    assert '"status": "success"' in result


def test_call_preserves_server_error():
    class ErrorClient:
        async def call_tool(self, name, arguments):
            return {
                "content": [{"type": "text", "text": "Document not found"}],
                "isError": True,
            }

    tools = MCPTools(FakeBridge())
    tools.tools["docs__read"] = (
        ErrorClient(),
        {"name": "read"},
    )

    result = asyncio.run(tools.call("docs__read", {}))

    assert result.startswith("error:")
    assert "Document not found" in result
