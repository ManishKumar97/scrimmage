"""Records the requests an agent sends to a model, inside the agent's own process.

The openai package sends every request with httpx2, and its older versions with httpx. So do many
agent frameworks. The send method of these packages is replaced by one that records the request.
"""

import functools
import importlib
import importlib.util
import json
from typing import Any, cast

from opentelemetry.trace import Span

from scrimmage.recording import Recording, set_error, set_exception
from scrimmage.spans import INPUT_TOKENS, OUTPUT_TOKENS

PATHS = ("/chat/completions", "/responses")  # the two ways to ask an OpenAI model


def record_model_calls(recording: Recording) -> None:
    for name in ("httpx2", "httpx"):
        if importlib.util.find_spec(name):  # only if the customer has it
            package = importlib.import_module(name)
            replace_send(package.Client, recording)
            replace_async_send(package.AsyncClient, recording)


def replace_send(client: Any, recording: Recording) -> None:
    real_send = client.send

    @functools.wraps(real_send)
    def recording_send(self: Any, request: Any, *, stream: bool = False, **kwargs: Any) -> Any:
        model = get_model(request)
        if model is None or not recording.agent_is_running:
            return real_send(self, request, stream=stream, **kwargs)
        with recording.start_model_call(model) as span:
            try:
                response = real_send(self, request, stream=stream, **kwargs)
            except BaseException as exc:
                set_exception(span, exc)
                raise
            read_response(span, response, stream)
        return response

    client.send = recording_send


def replace_async_send(client: Any, recording: Recording) -> None:
    """The same as replace_send for an async client. The only difference is the await."""
    real_send = client.send

    @functools.wraps(real_send)
    async def recording_send(
        self: Any, request: Any, *, stream: bool = False, **kwargs: Any
    ) -> Any:
        model = get_model(request)
        if model is None or not recording.agent_is_running:
            return await real_send(self, request, stream=stream, **kwargs)
        with recording.start_model_call(model) as span:
            try:
                response = await real_send(self, request, stream=stream, **kwargs)
            except BaseException as exc:
                set_exception(span, exc)
                raise
            read_response(span, response, stream)
        return response

    client.send = recording_send


def get_model(request: Any) -> str | None:
    """Return the model a request asks for, or None if it is no request to a model.

    The path decides and not the host, because many companies use Azure or a gateway of their own.
    """
    if request.method != "POST" or not request.url.path.endswith(PATHS):
        return None
    model = read_json(request).get("model")
    return model if isinstance(model, str) else None


def read_response(span: Span, response: Any, stream: bool) -> None:
    """Add the tokens or the error of the reply to the span."""
    # Reading a reply that comes in pieces would make the agent wait for the last one.
    body = {} if stream else read_json(response)
    if response.status_code >= 400:
        error = body.get("error")
        message = cast(dict[str, Any], error).get("message") if isinstance(error, dict) else None
        status = f"{response.status_code} {response.reason_phrase}"
        set_error(span, str(response.status_code), f"{status}: {message}" if message else status)
    usage = body.get("usage")
    if isinstance(usage, dict):
        tokens = cast(dict[str, Any], usage)
        # /responses and /chat/completions have different names for the same numbers.
        for attribute, names in (
            (INPUT_TOKENS, ("input_tokens", "prompt_tokens")),
            (OUTPUT_TOKENS, ("output_tokens", "completion_tokens")),
        ):
            count = tokens.get(names[0], tokens.get(names[1]))
            if isinstance(count, int):
                span.set_attribute(attribute, count)


def read_json(message: Any) -> dict[str, Any]:
    """Return the body of a request or a response, or an empty table if it is something else."""
    try:
        body = json.loads(message.content)
    except (ValueError, RuntimeError):  # not JSON, or a body that is sent in pieces
        return {}
    return cast(dict[str, Any], body) if isinstance(body, dict) else {}
