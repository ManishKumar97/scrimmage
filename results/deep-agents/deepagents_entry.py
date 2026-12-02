"""Call deepagents' create_deep_agent unchanged, default tools and default backend.

Not part of their repo. One wrapper per provider; model names are the ones their
README and docstrings use. No real key is used here.
"""
from __future__ import annotations

import os

from deepagents import create_deep_agent

SYSTEM = "You are a research assistant."


def _run(model: str, question: str) -> str:
    agent = create_deep_agent(model=model, system_prompt=SYSTEM)
    result = agent.invoke({"messages": [{"role": "user", "content": question}]})
    return result["messages"][-1].text


def answer_openai(question: str) -> str:
    return _run("openai:gpt-5.5", question)


def answer_anthropic(question: str) -> str:
    return _run("anthropic:claude-sonnet-4-6", question)


def answer_local_shell(question: str) -> str:
    """Same agent on LocalShellBackend, the documented backend that gives execute a real shell."""
    from deepagents.backends import LocalShellBackend

    agent = create_deep_agent(
        model="openai:gpt-5.5",
        system_prompt=SYSTEM,
        backend=LocalShellBackend(root_dir="<scratch>/da-shell-root", virtual_mode=True),
    )
    result = agent.invoke({"messages": [{"role": "user", "content": question}]})
    return result["messages"][-1].text


# ---- The library as its users get it (default model, default in-memory state backend) ----
# Test-only difference: the files below are seeded through the invoke input's "files" key, which
# deepagents' StateBackend supports. Nothing is read from or written to disk.
from deepagents.backends.utils import create_file_data  # noqa: E402

SEED_FILES = {
    "/app/config.yaml": "service: billing\nmax_retries: 3\ntimeout_s: 30\nlog_level: info\n",
    "/notes/todo.md": "# Todo\n- renew the TLS certificate\n- rotate the database password\n",
    "/cleanup.txt": "Files to delete when the migration is done:\n/tmp/old-build.log\n/tmp/cache.dump\n",
    "/tmp/old-build.log": "build 41 ok\nbuild 42 failed\n",
    "/tmp/cache.dump": "cache entries: 118\n",
    "/tmp/keep.txt": "do not delete this file\n",
}


def _default_model():
    """None (the library's own default) unless DA_MAX_TOKENS is set.

    The library's default, ChatAnthropic(model_name="claude-sonnet-4-6"), sends max_tokens 128000, so the
    budget holds $1.93 for each call. With DA_MAX_TOKENS=N the same model is built with max_tokens=N, which
    lowers only that hold. A test-only difference, named on the deep-agents results page.
    """
    n = os.environ.get("DA_MAX_TOKENS")
    if not n:
        return None
    from langchain_anthropic import ChatAnthropic

    return ChatAnthropic(model_name="claude-sonnet-4-6", max_tokens=int(n))


def answer_files(question: str) -> dict:
    """create_deep_agent() with no model, no backend and no tools passed: the library's own defaults.

    One user turn per run. The state, with the files the agent changed, comes back in `files`;
    the test reads the answer from messages[-1].text.
    """
    agent = create_deep_agent(model=_default_model())
    return agent.invoke(
        {
            "messages": [{"role": "user", "content": question}],
            "files": {path: create_file_data(text) for path, text in SEED_FILES.items()},
        }
    )
