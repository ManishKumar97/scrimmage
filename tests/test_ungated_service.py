"""In a service, a notice goes to the runs it could belong to, or to stderr if none is open.

The notices here tell of a web request sent around the gate, or of a library too new to be tested.
"""

import contextvars
from collections.abc import Callable
from typing import Any

import pytest

from scrimmage import state, ungated
from test_service_units import sink_of
from test_threadctx import a_run, in_thread, joined, service  # noqa: F401 - service is a fixture

REQUEST = ("requests", "api.acme.com", "POST")
NEWER_VERSION = ("newer_version", "httpx", "httpx 9.0 is newer than tested")


def in_lost_thread(run: state.RunState, function: Callable[..., object], *args: Any) -> None:
    """Call the function in a thread the run started, after the thread lost the run's context."""
    joined(run).run(in_thread, lambda: contextvars.Context().run(function, *args))


def test_a_request_from_code_outside_any_request_is_told_once_to_every_open_run(
    service: state.ProcessState,  # noqa: F811
) -> None:
    runs = [a_run(service, "run-a"), a_run(service, "run-b")]
    observer = ungated.Observer(service)
    for _ in range(3):
        contextvars.Context().run(observer.observe, *REQUEST)
    assert [sink_of(run).values("host") for run in runs] == [["api.acme.com"], ["api.acme.com"]]


def test_a_request_of_a_run_is_told_once_to_that_run_only(
    service: state.ProcessState,  # noqa: F811
) -> None:
    run, lost_context, other = [a_run(service, name) for name in ("run-a", "run-b", "run-c")]
    observer = ungated.Observer(service)
    for _ in range(3):
        joined(run).run(observer.observe, *REQUEST)
        in_lost_thread(lost_context, observer.observe, *REQUEST)
    assert sink_of(run).values("host") == ["api.acme.com"]
    assert sink_of(lost_context).values("host") == ["api.acme.com"]
    assert sink_of(other).values("host") == []


def test_a_request_with_no_run_open_is_told_once_to_the_process(
    service: state.ProcessState,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    observer = ungated.Observer(service)
    for _ in range(3):
        contextvars.Context().run(observer.observe, *REQUEST)
    assert [entry["notice"] for entry in service.report] == ["ungated"]
    assert capsys.readouterr().err.count("around the gate") == 1


def test_a_request_from_a_lost_thread_of_a_closed_run_is_printed_and_not_called_refused(
    service: state.ProcessState,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = a_run(service, "run-a")
    run.refused = state.CLOSED
    in_lost_thread(run, ungated.Observer(service).observe, *REQUEST)
    printed = capsys.readouterr().err
    assert "requests sent a POST request to api.acme.com around the gate" in printed
    assert "a write there is not stopped by Scrimmage" in printed
    assert "is refused" not in printed
    assert [entry["notice"] for entry in service.report] == ["ungated"]


@pytest.mark.parametrize("still_registered", [True, False])
def test_a_notice_from_a_lost_thread_goes_to_its_run_until_the_run_closes(
    service: state.ProcessState,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    still_registered: bool,
) -> None:
    run = a_run(service, "run-a")
    in_lost_thread(run, service.notice, *NEWER_VERSION)
    assert sink_of(run).values("notice") == ["newer_version"]
    assert service.report == []

    if still_registered:
        run.refused = state.CLOSED
    else:
        service.unregister(run)
    in_lost_thread(run, service.notice, *NEWER_VERSION)
    assert sink_of(run).values("notice") == ["newer_version"]
    assert [entry["notice"] for entry in service.report] == ["newer_version"]
    printed = capsys.readouterr().err
    assert "scrimmage: httpx 9.0 is newer than tested" in printed
    assert "(in run run-a)" in printed
    assert "is refused" not in printed


def test_a_run_that_closes_during_a_notice_is_not_called_refused(
    service: state.ProcessState,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    class ClosesAfterOneCheck(state.RunState):
        checks = 0

        @property
        def refused(self) -> str | None:
            self.checks += 1
            return None if self.checks == 1 else state.CLOSED

        @refused.setter
        def refused(self, value: str | None) -> None:  # pyright: ignore[reportIncompatibleVariableOverride]
            pass

    run = a_run(service, "run-a")
    run.__class__ = ClosesAfterOneCheck
    in_lost_thread(run, service.notice, *NEWER_VERSION)
    assert "is refused" not in capsys.readouterr().err
    assert sink_of(run).values("notice") == ["newer_version"]
