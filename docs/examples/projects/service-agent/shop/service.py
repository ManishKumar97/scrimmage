"""The order bot inside a web service: POST /chat with {message, session}."""

import asyncio

from fastapi import FastAPI
from pydantic import BaseModel

from shop.agent import answer

app = FastAPI()


class Ask(BaseModel):
    message: str
    session: str = ""


@app.post("/chat")
async def chat(ask: Ask) -> dict[str, str]:
    # The bot is sync, so it runs on the loop's executor; Scrimmage's run goes with it.
    reply = await asyncio.get_running_loop().run_in_executor(None, answer, ask.message)
    return {"reply": reply}
