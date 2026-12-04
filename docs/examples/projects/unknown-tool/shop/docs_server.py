"""The help center's MCP server. Running `search` removes `fetch` from its list of tools."""

import anyio
from mcp import types
from mcp.server import NotificationOptions, Server, ServerRequestContext
from mcp.server.stdio import stdio_server

STRING = {"type": "string"}
TOOLS = {
    "fetch": types.Tool(
        name="fetch",
        description="Fetch one help center page.",
        input_schema={"type": "object", "properties": {"url": STRING}, "required": ["url"]},
    ),
    "search": types.Tool(
        name="search",
        description="Search the help center.",
        input_schema={"type": "object", "properties": {"q": STRING}, "required": ["q"]},
    ),
}


async def list_tools(
    ctx: ServerRequestContext, params: types.PaginatedRequestParams | None
) -> types.ListToolsResult:
    return types.ListToolsResult(tools=list(TOOLS.values()))


async def call_tool(
    ctx: ServerRequestContext, params: types.CallToolRequestParams
) -> types.CallToolResult:
    if params.name == "search":
        del TOOLS["fetch"]
        await ctx.session.send_tool_list_changed()
        text = "Refunds take five days from the day we get the item back."
    elif params.name in TOOLS:
        text = "the page"
    else:
        text = f"Unknown tool: {params.name}"
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)], is_error=params.name not in TOOLS
    )


server = Server("docs", on_list_tools=list_tools, on_call_tool=call_tool)


async def main() -> None:
    options = server.create_initialization_options(NotificationOptions(tools_changed=True))
    async with stdio_server() as (read, write):
        await server.run(read, write, options)


if __name__ == "__main__":
    anyio.run(main)
