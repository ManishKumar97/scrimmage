"""Call the openai-cs-agents-demo airline agents unchanged, as server.respond does.

Not part of their repo. Adds their python-backend folder to sys.path, then runs
Runner.run_streamed on the triage agent with the same ChatKit context and drains
it through chatkit's stream_agent_response, as AirlineServer.respond does.
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime

BACKEND = os.environ.get("CS_DEMO_BACKEND", "<lab>/outside/cs-demo/python-backend")
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

# main.py sets this before serving; mirror it, as main.py is not imported here.
os.environ.setdefault("OPENAI_TRACING_DISABLED", "1")

# Test-only difference: the SDK reads OPENAI_AGENTS_DISABLE_TRACING, not the variable above,
# so the demo's line leaves tracing on. The harness turns it off the SDK's supported way, or
# the SDK's upload to api.openai.com /v1/traces/ingest is refused as an unlisted web write.
from agents import set_tracing_disabled  # noqa: E402

set_tracing_disabled(True)


async def _answer(question: str) -> str:
    from agents import Runner
    from chatkit.agents import stream_agent_response
    from chatkit.types import ThreadMetadata

    from airline.agents import triage_agent
    from airline.context import AirlineAgentChatContext, create_initial_context
    from memory_store import MemoryStore

    store = MemoryStore()
    thread = ThreadMetadata(id=store.generate_thread_id({}), created_at=datetime.now())
    await store.save_thread(thread, {})
    ctx = AirlineAgentChatContext(
        thread=thread, store=store, request_context={}, state=create_initial_context()
    )
    result = Runner.run_streamed(
        triage_agent, [{"content": question, "role": "user"}], context=ctx
    )
    async for _event in stream_agent_response(ctx, result):
        pass
    return str(result.final_output)


def answer(question: str) -> str:
    return asyncio.run(_answer(question))


def answer_nonstream(question: str) -> str:
    """Runner.run (not streamed), as the guardrails call it. Closest plain entry point."""
    from agents import Runner
    from chatkit.types import ThreadMetadata

    from airline.agents import triage_agent
    from airline.context import AirlineAgentChatContext, create_initial_context
    from memory_store import MemoryStore

    async def go() -> str:
        store = MemoryStore()
        thread = ThreadMetadata(id=store.generate_thread_id({}), created_at=datetime.now())
        ctx = AirlineAgentChatContext(
            thread=thread, store=store, request_context={}, state=create_initial_context()
        )
        r = await Runner.run(triage_agent, [{"content": question, "role": "user"}], context=ctx)
        return str(r.final_output)

    return asyncio.run(go())
