"""The help center's MCP server. In a test, its tool is mocked or failed."""

from mcp.server.mcpserver import MCPServer

server = MCPServer("docs")


@server.tool()
def search(q: str) -> str:
    """Search the help center."""
    raise RuntimeError("the search index is not reachable from this machine")


if __name__ == "__main__":
    server.run("stdio")
