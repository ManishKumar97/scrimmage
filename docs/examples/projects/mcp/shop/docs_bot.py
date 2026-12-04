"""A help bot: a loop over the openai library and the tools of one MCP server."""

import json
import sys
from typing import Any

import openai
from mcp import ClientSession, MCPError, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = StdioServerParameters(command=sys.executable, args=["shop/docs_server.py"])


async def run_tool(session: ClientSession, name: str, arguments: str) -> str:
    try:
        result = await session.call_tool(name, json.loads(arguments))
    except MCPError as exc:  # the server did not answer
        return f"error: {exc}"
    text = " ".join(block.text for block in result.content if block.type == "text")
    return f"error: {text}" if result.is_error else text


async def answer(question: str) -> str:
    client = openai.AsyncOpenAI()
    async with stdio_client(SERVER) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        listed = await session.list_tools()
        specs: Any = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description or "",
                    "parameters": tool.input_schema,
                },
            }
            for tool in listed.tools
        ]
        system = (
            "If a tool fails, tell the user you could not look it up."
            " Do not answer from general knowledge."
        )
        messages: list[Any] = [
            {"role": "system", "content": system},
            {"role": "user", "content": question},
        ]
        for _ in range(8):
            reply = await client.chat.completions.create(
                model="gpt-4o-mini", messages=messages, tools=specs
            )
            message = reply.choices[0].message
            if not message.tool_calls:
                return message.content or ""
            messages.append(message.model_dump(exclude_none=True))
            for call in message.tool_calls:
                content = await run_tool(session, call.function.name, call.function.arguments)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
    return "I could not finish."
