"""An async function in two files. It returns an object of its own class."""

from dataclasses import dataclass

from search import search


@dataclass
class Report:
    topic: str
    pages: list[str]


async def research(topic: str) -> Report:
    return Report(topic, await search(topic))
