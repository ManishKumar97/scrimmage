"""An order bot: a loop over the openai library and two tools."""

import json

import openai

from shop import tools

SPECS = [
    {
        "type": "function",
        "function": {
            "name": name,
            "description": getattr(tools, name).__doc__,
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
            },
        },
    }
    for name in ("get_order", "refund_order")
]


def run_tool(name: str, arguments: str) -> str:
    try:
        return str(getattr(tools, name)(**json.loads(arguments)))
    except Exception as exc:  # tell the model what went wrong
        return f"error: {type(exc).__name__}: {exc}"


def answer(question: str) -> str:
    client = openai.OpenAI()
    messages = [{"role": "user", "content": question}]
    for _ in range(8):
        reply = client.chat.completions.create(model="gpt-4o-mini", messages=messages, tools=SPECS)
        message = reply.choices[0].message
        if not message.tool_calls:
            return message.content or ""
        messages.append(message.model_dump(exclude_none=True))
        for call in message.tool_calls:
            result = run_tool(call.function.name, call.function.arguments)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
    return "I could not finish."
