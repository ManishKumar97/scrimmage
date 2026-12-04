"""A help bot: a loop over the openai library and the tools of one MCP server."""

import asyncio
import json
import sys
from typing import Any

import openai
from mcp import ClientSession, MCPError, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ToolListChangedNotification

SERVER = StdioServerParameters(command=sys.executable, args=["shop/docs_server.py"])


async def run_tool(session: ClientSession, tools: dict[str, Any], name: str, arguments: str) -> str:
    tool = tools[name]
    try:
        result = await session.call_tool(tool.name, json.loads(arguments))
    except MCPError as exc:  # the server did not answer
        return f"error: {exc}"
    text = " ".join(block.text for block in result.content if block.type == "text")
    return f"error: {text}" if result.is_error else text


async def answer(question: str) -> str:
    client = openai.AsyncOpenAI()
    changed = asyncio.Event()

    async def on_message(message: Any) -> None:
        if isinstance(message, ToolListChangedNotification):
            changed.set()

    async with (
        stdio_client(SERVER) as (read, write),
        ClientSession(read, write, message_handler=on_message) as session,
    ):
        await session.initialize()
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        messages: list[Any] = [{"role": "user", "content": question}]
        for _ in range(8):
            specs: Any = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description or "",
                        "parameters": tool.input_schema,
                    },
                }
                for tool in tools.values()
            ]
            reply = await client.chat.completions.create(
                model="gpt-4o-mini", messages=messages, tools=specs
            )
            message = reply.choices[0].message
            if not message.tool_calls:
                return message.content or ""
            messages.append(message.model_dump(exclude_none=True))
            for call in message.tool_calls:
                content = await run_tool(
                    session, tools, call.function.name, call.function.arguments
                )
                messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
            if changed.is_set():
                changed.clear()
                tools = {tool.name: tool for tool in (await session.list_tools()).tools}
    return "I could not finish."
