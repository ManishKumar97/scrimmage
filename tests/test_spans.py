"""Tests of spans.py."""

import json

from scrimmage.spans import Span, format_time, from_otlp, to_otlp


def test_a_span_is_the_same_after_writing_and_reading_it() -> None:
    attributes = {"text": "Größe", "yes": True, "number": 2**60, "part": 0.5, "list": ["a", 1]}
    ended = Span("a", "1" * 32, "2" * 16, "3" * 16, 5, 7, attributes, error="x", is_request=True)
    running = Span("a", "1" * 32, "2" * 16, None, 5, None, {})
    for span in (ended, running):
        assert from_otlp(json.loads(json.dumps(to_otlp(span)))) == span


def test_a_time_is_utc() -> None:
    assert format_time(1_798_676_102_480_999_999) == "2026-12-31T00:15:02.480Z"
