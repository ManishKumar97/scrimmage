"""Replaces secrets with the name of their environment variable, such as <OPENAI_API_KEY>."""

import dataclasses
import json
import re
from collections.abc import Mapping
from enum import Enum
from typing import Any, cast

SECRET_NAME = re.compile("KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.IGNORECASE)
URL_PASSWORD = re.compile(r"://[^/\s:@]*:([^/\s@]+)@")  # as in postgres://ada:password@host/shop
MIN_LENGTH = 8  # a short value such as true or 1 would match in too many places


def find_secrets(environment: Mapping[str, str]) -> dict[str, str]:
    """Return the name of the variable for each secret value."""
    secrets: dict[str, str] = {}
    for name, value in environment.items():
        if SECRET_NAME.search(name):
            secrets[value] = name
        for password in URL_PASSWORD.findall(value):
            secrets[password] = name
    return {value: name for value, name in secrets.items() if len(value) >= MIN_LENGTH}


def redact_text(text: str, secrets: dict[str, str]) -> str:
    for value in sorted(secrets, key=len, reverse=True):  # one secret can be a part of another
        text = text.replace(value, f"<{secrets[value]}>")
        in_json = json.dumps(value, ensure_ascii=False)[1:-1]  # a quote in it becomes \\"
        text = text.replace(in_json, f"<{secrets[value]}>")
    return text


def redact(value: Any, secrets: dict[str, str]) -> Any:
    """Return a copy without secrets, of a text or of anything that holds texts."""
    if isinstance(value, Enum):
        return value
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, list):
        return [redact(item, secrets) for item in cast(list[Any], value)]
    if isinstance(value, dict):
        table = cast(dict[str, Any], value)
        return {redact_text(key, secrets): redact(item, secrets) for key, item in table.items()}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = {
            f.name: redact(getattr(value, f.name), secrets) for f in dataclasses.fields(value)
        }
        return dataclasses.replace(value, **fields)
    return value
