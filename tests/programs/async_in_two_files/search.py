"""Used by program.py."""

import asyncio


async def search(topic: str) -> list[str]:
    await asyncio.sleep(0)
    return [f"{topic} for beginners"]
