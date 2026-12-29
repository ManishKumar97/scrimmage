"""Tests of the decision for one call. A fault wins, then a mock, then real, else it is refused."""

import dataclasses
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

import pytest

from scrimmage.config import Fault, Mock
from scrimmage.decide import Call, Counters, Decision, Miss, decide, missed, schedule
from scrimmage.plan import Plan
from scrimmage.state import RunState

GET_ORDER = Call("tool", "tool:get_order", "get_order")
GET_STOCK = Call("tool", "tool:get_stock", "get_stock", args={"sku": "1"})
MOCK = Mock("tool:get_order", "shipped", None)
MOCK_FOR_ORDER_1 = Mock("tool:get_order", "shipped", None, args={"order_id": 1})
TIMEOUT = Fault("tool:get_order", "timeout", "always")
# An append fault adds text to the result of a call that still happens.
APPEND = Fault("tool:get_order", "append", "always", text="x")

MODEL_NAME = "gpt-4o-mini"
MODEL_CALL = Call("model", "model:openai", "chat", "openai", "POST", model=MODEL_NAME)
OTHER_MODEL_CALL = dataclasses.replace(MODEL_CALL, model="gpt-4.1")
UNNAMED_MODEL_CALL = dataclasses.replace(MODEL_CALL, model=None)

WEB_HOST = "http:orders.acme.internal"


def make_plan(
    mocks: Sequence[Mock] = (), faults: Sequence[Fault] = (), real: Sequence[str] = ()
) -> Plan:
    return Plan("run-1", "t", "row", tuple(mocks), tuple(faults), (), tuple(real), 60.0)


def decide_all(plan: Plan, *calls: Call) -> list[Decision]:
    """Count and decide the calls of one run, in order."""
    counters = Counters(plan)
    return [decide(call, plan, counters.note(call)) for call in calls]


def decide_one(plan: Plan, call: Call) -> Decision:
    return decide_all(plan, call)[0]


def find_miss(plan: Plan, call: Call) -> Miss | None:
    return missed(call, plan, decide_one(plan, call))


def get_order(args: object) -> Call:
    return dataclasses.replace(GET_ORDER, args=args)


def model_request(key: str | None, retry: int = 0) -> Call:
    """One attempt at a model request. The key is the same for every retry of it."""
    return dataclasses.replace(MODEL_CALL, key=key, retry=retry)


def web_request(method: str, path: str) -> Call:
    return Call("http", WEB_HOST, path, None, method)


def test_a_fault_wins_over_a_mock() -> None:
    plan = make_plan([MOCK], [TIMEOUT], real=["tool:get_order"])
    assert decide_one(plan, GET_ORDER) == Decision("fault", fault=0, n=1)


def test_a_mock_wins_over_real() -> None:
    plan = make_plan([MOCK], real=["tool:get_order"])
    assert decide_one(plan, GET_ORDER) == Decision("mock", mock=0)


@pytest.mark.parametrize("real", ["tool:get_order", "tool:*"])
def test_a_listed_tool_runs_for_real(real: str) -> None:
    assert decide_one(make_plan(real=[real]), GET_ORDER) == Decision("real")


def test_an_unlisted_unmocked_tool_is_refused() -> None:
    plan = make_plan(real=["tool:get_stock"])
    assert decide_one(plan, GET_ORDER) == Decision("refused", reason="unlisted")


def test_an_mcp_tool_can_be_named_without_its_server() -> None:
    call = Call("mcp", "mcp:docs/search", "search", short="mcp:search", args={"q": "refunds"})
    assert decide_one(make_plan([Mock("mcp:search", "", None)]), call).action == "mock"
    assert decide_one(make_plan([Mock("mcp:lookup", "", None)]), call).action == "refused"

    # The mock answers other arguments, so the call is a miss and the real entry decides.
    other_arguments = Mock("mcp:search", "", None, args={"q": "orders"})
    plan = make_plan([other_arguments], real=["mcp:search"])
    assert decide_one(plan, call).action == "real"
    assert find_miss(plan, call) == Miss("arguments", 0, ("q",), True)


# Web requests


def test_a_write_to_a_model_host_that_is_not_a_model_call_is_refused() -> None:
    write = Call("http", "http:api.openai.com", "/v1/fine_tuning/jobs", "openai", "POST")
    read = Call("http", "http:api.openai.com", "/v1/files", "openai", "GET")
    assert decide_one(make_plan(), write) == Decision("refused", reason="web_write")
    assert decide_one(make_plan(), read) == Decision("real")


def test_a_real_entry_for_one_method_and_path_lets_only_that_web_write_run() -> None:
    plan = make_plan(real=[f"{WEB_HOST} POST /orders"])
    refused = Decision("refused", reason="web_write")
    assert decide_one(plan, web_request("POST", "/orders")) == Decision("real")
    assert decide_one(plan, web_request("POST", "/refunds")) == refused
    assert decide_one(plan, web_request("DELETE", "/orders")) == refused

    whole_host = make_plan(real=[WEB_HOST])
    assert decide_one(whole_host, web_request("POST", "/refunds")) == Decision("real")


def test_a_web_mock_or_fault_can_name_one_method_and_path() -> None:
    requests = [
        web_request("POST", "/orders"),
        web_request("GET", "/orders"),
        web_request("POST", "/orders/1"),
    ]
    mock = Mock(WEB_HOST, None, None, method="POST", path="/orders")
    decisions = decide_all(make_plan([mock]), *requests)
    assert [d.action for d in decisions] == ["mock", "real", "refused"]

    fault = Fault(WEB_HOST, "status 503", "always", method="POST", path="/orders")
    decisions = decide_all(make_plan(faults=[fault]), *requests)
    assert [d.action for d in decisions] == ["fault", "real", "refused"]

    whole_host = Mock(WEB_HOST, None, None)
    decisions = decide_all(make_plan([whole_host]), *requests)
    assert [d.action for d in decisions] == ["mock", "mock", "mock"]


# When a fault fires


@pytest.mark.parametrize(
    ("when", "fault_numbers"),
    [
        ("always", [1, 2, 3, 4]),
        ("first 3", [1, 2, 3, None]),
        ("call 2", [None, 2, None, None]),
        ("requests 1", [1, 1, 1, 1]),
    ],
)
def test_a_fault_fires_on_the_attempts_its_schedule_names(
    when: str, fault_numbers: list[int | None]
) -> None:
    """The four calls are one model request and three retries of it."""
    plan = make_plan(faults=[Fault("model", "status 429", when)])
    attempts = [model_request("a", retry) for retry in range(4)]
    assert decide_all(plan, *attempts) == [
        Decision("real") if n is None else Decision("fault", fault=0, n=n) for n in fault_numbers
    ]


def test_only_a_retry_of_a_known_request_keeps_its_number() -> None:
    plan = make_plan(faults=[Fault("model", "status 429", "requests 4")])
    calls_and_numbers = [
        (model_request("a"), 1),
        (model_request("a", retry=1), 1),
        (model_request("a"), 2),  # the same body sent again is a new request
        (model_request("a", retry=1), 2),
        (model_request("b", retry=1), 3),  # a retry of a request that was never seen
        (model_request(None, retry=1), 4),  # nothing ties it to a request
        (model_request("c"), 0),  # the fifth request gets no fault
    ]
    decisions = decide_all(plan, *[call for call, _ in calls_and_numbers])
    assert [d.n for d in decisions] == [number for _, number in calls_and_numbers]
    assert decisions[-1] == Decision("real")


def test_two_requests_at_once_each_keep_their_own_number() -> None:
    plan = make_plan(faults=[Fault("model", "status 429", "requests 1")])
    counters = Counters(plan)
    start = threading.Barrier(2)

    def send(key: str) -> list[str]:
        start.wait(timeout=10)
        attempts = [model_request(key, retry) for retry in range(3)]
        return [decide(call, plan, counters.note(call)).action for call in attempts]

    with ThreadPoolExecutor(2) as threads:
        actions = sorted(threads.map(send, ["thread-a", "thread-b"]))
    # Either request may be the first. That one fails with all its retries.
    assert actions == [["fault"] * 3, ["real"] * 3]


def test_a_fault_counts_only_calls_it_names() -> None:
    stock_fault = Fault("tool:get_stock", "timeout", "always")
    second_call = Fault("tool:get_order", "timeout", "call 2")
    plan = make_plan(faults=[stock_fault, second_call, TIMEOUT])
    counters = Counters(plan)
    assert counters.note(GET_ORDER) == [0, 1, 1]
    assert counters.note(GET_STOCK) == [1, 0, 0]
    assert counters.note(GET_ORDER) == [0, 2, 2]


@pytest.mark.parametrize("when", ["once 1", "first", "first x"])
def test_an_unknown_schedule_is_an_error(when: str) -> None:
    with pytest.raises(ValueError, match="is not a schedule"):
        schedule(when)


# Model calls


def test_a_model_call_runs_for_real_unless_a_fault_fires() -> None:
    assert decide_one(make_plan(), MODEL_CALL) == Decision("real")
    plan = make_plan(faults=[Fault("model", "status 429", "always")])
    assert decide_one(plan, MODEL_CALL).action == "fault"


@pytest.mark.parametrize(
    ("fault_label", "call_label", "action"),
    [
        ("model", "model:openai", "fault"),
        ("model", "model:openai/embeddings", "real"),
        ("model", "tool:get_order", "real"),
        ("model:openai", "model:openai", "fault"),
        ("model:*/embeddings", "model:openai/embeddings", "fault"),
        ("model:*/embeddings", "model:openai", "real"),
    ],
)
def test_a_fault_on_model_means_chat_calls_only(
    fault_label: str, call_label: str, action: str
) -> None:
    kind = "tool" if call_label == "tool:get_order" else "model"
    plan = make_plan(faults=[Fault(fault_label, "timeout", "always")], real=["tool:*"])
    assert decide_one(plan, Call(kind, call_label, "name")).action == action


@pytest.mark.parametrize(
    ("sent", "action"),
    [
        ("gpt-4o-mini", "fault"),
        ("gpt-4o-mini-2024-07-18", "real"),
        ("gpt-4o", "real"),
        ("GPT-4o-mini", "real"),
        ("", "real"),
    ],
)
def test_a_fault_names_the_whole_model_name(sent: str, action: str) -> None:
    plan = make_plan(faults=[Fault("model", "status 429", "always", model="gpt-4o-mini")])
    assert decide_one(plan, dataclasses.replace(MODEL_CALL, model=sent)).action == action


def test_a_model_fault_counts_only_calls_to_that_model() -> None:
    plan = make_plan(faults=[Fault("model", "status 429", "requests 1", model=MODEL_NAME)])
    other = dataclasses.replace(OTHER_MODEL_CALL, key="other")
    calls = [other, model_request("a"), other, model_request("a", retry=1)]
    fault = Decision("fault", fault=0, n=1)
    assert decide_all(plan, *calls) == [Decision("real"), fault, Decision("real"), fault]


def test_a_call_with_no_readable_name_is_refused_when_a_fault_names_a_model() -> None:
    plan = make_plan(faults=[Fault("model", "status 429", "first 1", model=MODEL_NAME)])
    refused = Decision("refused", reason="unreadable_model")
    # The refused call takes no number, and it is refused even after the fault is used up.
    assert decide_all(plan, UNNAMED_MODEL_CALL, MODEL_CALL, UNNAMED_MODEL_CALL) == [
        refused,
        Decision("fault", fault=0, n=1),
        refused,
    ]


def test_a_call_needs_no_readable_name_when_no_fault_on_it_names_a_model() -> None:
    chat_fault = Fault("model", "status 429", "always", model=MODEL_NAME)
    embedding = Call("model", "model:openai/embeddings", "embeddings")
    assert decide_one(make_plan(faults=[chat_fault]), embedding) == Decision("real")

    any_model = Fault("model", "status 429", "always")
    assert decide_one(make_plan(faults=[any_model]), UNNAMED_MODEL_CALL).action == "fault"


def test_a_fault_that_fires_comes_before_the_refusal_as_the_decision_order_says() -> None:
    any_model = Fault("model", "status 429", "always")
    one_model = Fault("model", "status 429", "always", model=MODEL_NAME)
    plan = make_plan(faults=[any_model, one_model])
    assert decide_one(plan, UNNAMED_MODEL_CALL) == Decision("fault", fault=0, n=1)


# Mocks that answer only some arguments


def test_a_hand_written_mock_answers_every_call() -> None:
    for args in ({"order_id": 1}, {"order_id": 2}, None):
        assert decide_one(make_plan([MOCK]), get_order(args)).action == "mock"


def test_a_hand_written_mock_with_args_answers_only_those_arguments() -> None:
    listed = make_plan([MOCK_FOR_ORDER_1], real=["tool:get_order"])
    unlisted = make_plan([MOCK_FOR_ORDER_1])
    assert decide_one(listed, get_order({"order_id": 1})) == Decision("mock", mock=0)
    # True equals 1 in Python, but it is not the same argument. None means not readable.
    for args in ({"order_id": 2}, {"order_id": True}, {"order_id": 1, "extra": 1}, None):
        assert decide_one(listed, get_order(args)) == Decision("real")
        assert decide_one(unlisted, get_order(args)) == Decision("refused", reason="unlisted")


def test_a_call_one_mock_misses_goes_on_to_the_next_mock() -> None:
    mock_for_order_2 = dataclasses.replace(MOCK_FOR_ORDER_1, args={"order_id": 2})
    plan = make_plan([MOCK_FOR_ORDER_1, mock_for_order_2])
    assert decide_one(plan, get_order({"order_id": 2})) == Decision("mock", mock=1)


def test_a_miss_under_a_wildcard_is_refused() -> None:
    plan = make_plan([MOCK_FOR_ORDER_1], real=["tool:*"])
    assert decide_one(plan, GET_STOCK) == Decision("real")
    assert decide_one(plan, get_order({"order_id": 1})) == Decision("mock", mock=0)
    missed_call = get_order({"order_id": 2})
    assert decide_one(plan, missed_call) == Decision("refused", reason="unlisted")


# Faults that change the result of a call that still happens


@pytest.mark.parametrize("do", ["append", "slow 2s"])
def test_a_fault_that_changes_a_result_keeps_the_real_call_or_the_mock(do: str) -> None:
    fault = Fault("tool:get_order", do, "always")
    real = make_plan(faults=[fault], real=["tool:get_order"])
    assert decide_one(real, GET_ORDER) == Decision("fault", fault=0, n=1, under="real")
    mocked = make_plan([MOCK], [fault])
    assert decide_one(mocked, GET_ORDER) == Decision("fault", fault=0, n=1, mock=0, under="mock")


def test_a_fault_that_changes_a_result_never_lets_a_refused_tool_run() -> None:
    plan = make_plan([MOCK_FOR_ORDER_1], [APPEND])
    # The refused call still counts, so the next one is the fault's second.
    assert decide_all(plan, get_order({"order_id": 2}), get_order({"order_id": 1})) == [
        Decision("refused", reason="unlisted"),
        Decision("fault", fault=0, n=2, mock=0, under="mock"),
    ]


def test_a_fault_that_changes_a_result_never_lets_an_unlisted_web_write_run() -> None:
    fault = Fault(WEB_HOST, "append", "always", text="x")
    write = web_request("POST", "/refunds")
    unlisted = make_plan(faults=[fault])
    assert decide_one(unlisted, write) == Decision("refused", reason="web_write")
    assert decide_one(unlisted, web_request("GET", "/orders/1")).under == "real"
    listed = make_plan(faults=[fault], real=[f"{WEB_HOST} POST"])
    assert decide_one(listed, write).under == "real"


# A miss is a call that no mock answered. The report names the nearest mock.


@pytest.mark.parametrize(
    ("args", "miss"),
    [
        ({"order_id": "1", "city": "x"}, Miss("arguments", 1, ("order_id",), True)),
        ({"order_id": "9", "city": "x", "new": 1}, Miss("arguments", 1, ("new",), True)),
        ({"order_id": "9"}, Miss("arguments", 1, ("city",), True)),
        ({"order_id": "9", "city": "x", "count": True}, Miss("arguments", 0, ("count",), True)),
        (None, Miss("arguments", 0, (), False)),
    ],
    ids=["value", "added", "missing", "type", "not_readable"],
)
def test_a_missed_tool_call_names_the_mock_with_the_fewest_different_arguments(
    args: object, miss: Miss
) -> None:
    three_arguments = Mock(
        "tool:get_order", "", None, args={"order_id": "9", "city": "x", "count": 1}
    )
    two_arguments = Mock("tool:get_order", "", None, args={"order_id": "9", "city": "x"})
    mocks = [three_arguments, two_arguments, two_arguments]
    assert find_miss(make_plan(mocks, real=["tool:get_order"]), get_order(args)) == miss


@pytest.mark.parametrize(
    ("mocks", "miss"),
    [
        pytest.param(
            [
                Mock("http:billing.acme.internal", None, None, path="/orders/1/status"),
                Mock(WEB_HOST, None, None, path="/orders/9"),
                Mock(WEB_HOST, None, None, path="/orders/1/refund"),
            ],
            Miss("request", 2, ("path",), True),
            id="longest_shared_start_on_the_same_host",
        ),
        pytest.param(
            [
                Mock(WEB_HOST, None, None, path="/stock/1/status"),
                Mock(WEB_HOST, None, None, path="/orders"),
            ],
            Miss("request", 1, ("path",), True),
            id="a_shared_end_does_not_count",
        ),
        pytest.param(
            [
                Mock(WEB_HOST, None, None, method="POST", path="/orders/1/status"),
                Mock(WEB_HOST, None, None, method="GET", path="/orders/2"),
            ],
            Miss("request", 1, ("path",), True),
            id="same_method_before_nearer_path",
        ),
        pytest.param(
            [Mock(WEB_HOST, None, None, method="POST")],
            Miss("request", 0, ("method",), True),
            id="only_the_method_differs",
        ),
        pytest.param([], None, id="no_mock"),
    ],
)
def test_a_missed_web_request_names_the_nearest_mock(mocks: list[Mock], miss: Miss | None) -> None:
    assert find_miss(make_plan(mocks), web_request("GET", "/orders/1/status")) == miss


def test_a_call_with_no_mock_of_its_own_is_a_miss_only_when_it_is_refused() -> None:
    listed = make_plan([MOCK_FOR_ORDER_1], real=["tool:get_stock"])
    assert find_miss(listed, GET_STOCK) is None
    unlisted = make_plan([MOCK_FOR_ORDER_1])
    assert find_miss(unlisted, GET_STOCK) == Miss("no_mock", known=True)
    # A test that has no mock with args gets no such note.
    assert find_miss(make_plan([MOCK]), GET_STOCK) is None


def test_a_call_that_a_mock_could_not_have_answered_is_not_a_miss() -> None:
    plan = make_plan([MOCK_FOR_ORDER_1], [TIMEOUT])
    assert find_miss(plan, get_order({"order_id": 2})) is None  # the fault answered
    assert find_miss(plan, MODEL_CALL) is None
    assert find_miss(plan, Call("process", "process:python", "python")) is None
    # After one refusal, a run refuses every later call as poisoned.
    poisoned = Decision("refused", reason="poisoned")
    assert missed(get_order({"order_id": 2}), plan, poisoned) is None


def test_a_miss_is_still_reported_when_a_fault_changes_the_real_result() -> None:
    plan = make_plan([MOCK_FOR_ORDER_1], [APPEND], real=["tool:get_order"])
    call = get_order({"order_id": 2})
    miss = RunState.found_miss(call, plan, decide_one(plan, call))
    assert miss == Miss("arguments", 0, ("order_id",), True)

    mocked_call = get_order({"order_id": 1})
    assert RunState.found_miss(mocked_call, plan, decide_one(plan, mocked_call)) is None


def test_a_call_and_a_decision_are_made_once_and_never_changed() -> None:
    for made, name in (
        (GET_ORDER, "label"),
        (Decision("real"), "reason"),
        (Miss("no_mock"), "known"),
    ):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(made, name, "x")


def test_a_call_is_a_marked_first_attempt_unless_said_otherwise() -> None:
    call = Call("tool", "tool:x", "x")
    assert (call.retry, call.marked, call.args, call.key) == (0, True, None, None)
