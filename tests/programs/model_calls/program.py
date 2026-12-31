"""Asks a model in each way the openai package has. The answer says what came back."""

import importlib
import os

import openai
import tools

QUESTION = "Where is order 1234?"


def ask(way: str, model: str = "gpt-test") -> str | None:
    client = openai.OpenAI(api_key="test", max_retries=1)
    if way == "chat":
        tools.get_order()
        chat = client.chat.completions.create(
            model=model, messages=[{"role": "user", "content": QUESTION}]
        )
        return chat.choices[0].message.content
    if way == "stream":
        pieces = client.responses.create(model=model, input=QUESTION, stream=True)
        return "".join(
            piece.delta for piece in pieces if piece.type == "response.output_text.delta"
        )
    return client.responses.create(model=model, input=QUESTION).output_text


async def ask_async(model: str = "gpt-test") -> str:
    client = openai.AsyncOpenAI(api_key="test", max_retries=0)
    return (await client.responses.create(model=model, input=QUESTION)).output_text


async def run(way: str, model: str = "gpt-test") -> str | None:
    if way == "async":
        return await ask_async(model)
    if way == "httpx":  # as openai before version 3 does
        url = f"{os.environ['OPENAI_BASE_URL']}/responses"
        reply = importlib.import_module("httpx").post(url, json={"model": model})
        return reply.json()["output"][0]["content"][0]["text"]
    return ask(way, model)


def asks_a_model_too(answer: str) -> bool:
    return ask("responses", "gpt-judge") == answer
