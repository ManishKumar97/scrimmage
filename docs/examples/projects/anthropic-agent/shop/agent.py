"""An order bot: a loop over the anthropic library and two tools."""

import anthropic

from shop import tools

SPECS = [
    {
        "name": name,
        "description": getattr(tools, name).__doc__,
        "input_schema": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    }
    for name in ("get_order", "refund_order")
]


def run_tool(name: str, arguments: dict) -> dict:
    try:
        return {"content": str(getattr(tools, name)(**arguments))}
    except Exception as exc:  # tell the model what went wrong
        return {"content": f"error: {type(exc).__name__}: {exc}", "is_error": True}


def answer(question: str) -> str:
    client = anthropic.Anthropic()
    messages = [{"role": "user", "content": question}]
    try:
        for _ in range(8):
            reply = client.messages.create(
                model="claude-haiku-5-5", max_tokens=512, messages=messages, tools=SPECS
            )
            calls = [block for block in reply.content if block.type == "tool_use"]
            if not calls:
                return "".join(block.text for block in reply.content if block.type == "text")
            content = [block.model_dump(exclude_none=True) for block in reply.content]
            messages.append({"role": "assistant", "content": content})
            results = [
                {"type": "tool_result", "tool_use_id": call.id, **run_tool(call.name, call.input)}
                for call in calls
            ]
            messages.append({"role": "user", "content": results})
    except anthropic.APIStatusError as error:  # the library has already retried it twice
        return f"the model failed: {type(error).__name__}"
    return "I could not finish."
