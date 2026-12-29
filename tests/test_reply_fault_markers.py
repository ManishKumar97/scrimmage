"""Tests of how a run knows that a request carries a reply that a fault changed.

The run keeps a small marker for each such reply and compares every later request with them.
"""

import pickle
import time

from model_gate import Sink
from scrimmage import provider_openai, state
from scrimmage.plan import Plan
from scrimmage.providers.impl.wire import wrap_fields
from scrimmage.providers.registry import built_in

LABEL = "model:openai"
OPENAI = built_in().get("openai")
Message = dict[str, object]


def new_run() -> state.RunState:
    return state.RunState(Plan("run-1", "t", "baseline", (), (), (), (), 60.0), Sink(), [])


def user(text: str) -> Message:
    return {"role": "user", "content": text}


def add_faulted_reply(run: state.RunState, messages: list[Message], text: str) -> Message:
    """Mark a faulted reply to these messages, and return it as the agent sends it back."""
    fields: dict[str, object] = {"model": "gpt-4o-mini", "messages": messages}
    message: Message = {"role": "assistant", "content": text}
    reply = provider_openai.chat_reply(fields, 0, {**message, "refusal": None}, "stop")
    marker = provider_openai.given(wrap_fields(fields), reply, ids_only=False)
    run.add_reply_fault_markers(LABEL, marker)
    return message


def carries_fault(run: state.RunState, messages: list[Message]) -> bool:
    request = wrap_fields({"model": "gpt-4o-mini", "messages": messages})
    return run.carries_reply_fault(LABEL, OPENAI, "/v1/chat/completions", request)


def test_a_request_is_matched_with_each_faulted_reply_on_its_own() -> None:
    """Two conversations share their first message, and each got a faulted reply."""
    run = new_run()
    question = user("Where is order 1234?")
    late, please_help, again = user("It is late."), user("Help."), user("Try again.")
    short_reply = add_faulted_reply(run, [question], "Short reply.")
    long_reply = add_faulted_reply(run, [question, late, please_help], "Long reply.")

    assert carries_fault(run, [question, short_reply, again])
    assert carries_fault(run, [question, late, please_help, long_reply, again])

    assert not carries_fault(run, [question, late, user("Help!"), long_reply, again])
    assert not carries_fault(run, [question, late, please_help, again])


def test_a_long_run_with_every_reply_faulted_stays_small_and_quick() -> None:
    run = new_run()
    messages: list[Message] = [{"role": "system", "content": "You help."}]
    for turn in range(300):
        messages.append(user(f"{turn} " + "u" * 2000))
        messages.append(add_faulted_reply(run, messages, f"{turn} " + "r" * 500))
    messages.append(user("next"))
    # With another system message nothing matches, so every marker is compared.
    unrelated: list[Message] = [{"role": "system", "content": "You help well."}, *messages[1:]]

    markers = pickle.dumps(run.reply_fault_markers)
    assert len(markers) < 1_000_000

    for request, expected in ((messages, True), (unrelated, False)):
        seconds: list[float] = []
        for _ in range(3):
            # CPU time, because a busy machine can stretch the wall clock.
            start = time.thread_time()
            assert carries_fault(run, request) is expected
            seconds.append(time.thread_time() - start)
        assert min(seconds) < 0.050
