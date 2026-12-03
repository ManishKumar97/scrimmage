"""The plan: what the SDK does in one run. Data only, never code."""

import math
from dataclasses import dataclass
from functools import cached_property
from typing import cast

from scrimmage import labels
from scrimmage.config import (
    DEFAULT_RESERVE_OUTPUT_TOKENS,
    MAX_GRACE_S,
    SCHEDULE,
    Config,
    Fault,
    Mock,
    ModelHost,
    Test,
    form_problem,
    retry_after_problem,
    tool_problem,
    word_problem,
)
from scrimmage.judge import Rules
from scrimmage.prices import FEE_KEYS, Rates, in_order
from scrimmage.providers.registry import ProviderRegistry, registry_for

PLAN_VERSION = 1
# The keys a fault has in a plan. A runner of a later version may send one this SDK does not
# know, and running the fault without it would run a fault nobody asked for.
PLAN_FAULT_KEYS = frozenset(
    {
        "call",
        "do",
        "when",
        "raises",
        "method",
        "path",
        "model",
        "text",
        "find",
        "retry_after",
        "form",
        "tool",
        "as_error",
    }
)


def listed_hosts(hosts: tuple[ModelHost, ...]) -> tuple[tuple[str, str], ...]:
    return tuple((h.host, h.provider) for h in hosts)


@dataclass(frozen=True)
class Plan:
    run: str
    test: str
    row: str
    mocks: tuple[Mock, ...]
    faults: tuple[Fault, ...]
    tools: tuple[str, ...]
    real: tuple[str, ...]
    time_limit_s: float
    # import path -> the name the model sees, for tools whose two names differ
    renames: tuple[tuple[str, str], ...] = ()
    model_hosts: tuple[ModelHost, ...] = ()
    budget_usd: float | None = None  # None: no budget, so no reservations
    reserve_output_tokens: int = DEFAULT_RESERVE_OUTPUT_TOKENS
    max_reply_tokens: int | None = None  # set: every model call is limited to this output
    hold_output_tokens: int | None = None  # set: a call is held for at most this output
    prices: tuple[tuple[str, Rates], ...] = ()  # [agent.prices]: flat, by model name
    # The team's scrimmage-runs/prices.toml, as (provider, rows) for each of its sections.
    file_prices: tuple[tuple[str, tuple[tuple[str, Rates], ...]], ...] = ()
    # The same file's [provider.fees], as (provider, (fee, dollars for each request)).
    file_fees: tuple[tuple[str, tuple[tuple[str, float], ...]], ...] = ()
    service_tier: str | None = None  # the tier a request that names none is held at
    children: bool = False  # child processes fire faults too
    unavailable: str | None = None  # why a child has no plan; such a plan is never sent
    record: bool = False  # scrimmage record: real calls' lines carry what a mock needs
    probe: bool = (
        False  # scrimmage init --probe: the first model request that offers tools ends the run
    )
    # How long the run had been going when the runner sent this copy, on the runner's clock.
    # The runner adds it to each copy it serves, so the SDK's time limit counts from the
    # runner's start, however long the program took to load.
    elapsed_s: float = 0.0
    # The values ${NAME} filled in, which the SDK removes from every line and side-folder item
    # before either is hashed. Sent with the plan only; never written to a file.
    scrub: tuple[str, ...] = ()
    # The run's own key for the hashes of the values a line keeps (see linked_values). Random per
    # run, held by the runner and the SDK; sent with the plan only: never written to a file.
    ids_key: str = ""
    service: bool = False  # a run of an agent inside a web service, one request long
    record_grace_s: float = 0.0  # in a service: the record stays open this long after the reply
    # In a service: calls work outside any request may make for real while this run is open.
    background_real: tuple[str, ...] = ()
    # [agent] writes: the gate keeps a write's line and the line of a failed call, rather than
    # drop it under a full queue, because the check for a write after a failed read needs both.
    writes: tuple[str, ...] = ()
    # [agent] evaluator: the function whose calls the gate marks, so no check reads them as the
    # agent's. The process wraps it when its module is imported.
    evaluator: str = ""

    @cached_property
    def registry(self) -> ProviderRegistry:
        """The providers this run's requests are for, built once for these model hosts and
        kept on the plan."""
        return registry_for(listed_hosts(self.model_hosts))

    def prices_for(self, provider: str) -> tuple[tuple[str, Rates], ...]:
        """The rows that price this provider's calls before the shipped file: [agent.prices],
        then the team's file section for the provider."""
        return in_order(
            self.prices,
            dict(self.file_prices).get(provider, ()),
            self.registry.get(provider).snapshot_family,
        )

    def fees_for(self, provider: str) -> dict[str, float]:
        """The team file's per-request fees for this provider, which come before the shipped
        file's: a fee a model row sets for itself still comes first."""
        return dict(dict(self.file_fees).get(provider, ()))

    def tool_names(self) -> list[str]:
        """Every tool's final name: the one the model sees."""
        renames = dict(self.renames)
        return [labels.tool_name(path, renames) for path in self.tools]

    def to_json(self) -> dict[str, object]:
        doc: dict[str, object] = {
            "v": PLAN_VERSION,
            "run": self.run,
            "test": self.test,
            "row": self.row,
            "mocks": [mock_json(m) for m in self.mocks],
            "faults": [fault_json(f) for f in self.faults],
            "tools": list(self.tools),
            "real": list(self.real),
            "children": self.children,
            "time_limit_s": self.time_limit_s,
            "model_hosts": [{"host": h.host, "provider": h.provider} for h in self.model_hosts],
            "budget": {
                "limit_usd": self.budget_usd,
                "reserve_output_tokens": self.reserve_output_tokens,
                "prices": {m: price_json(p) for m, p in self.prices},
            },
        }
        if self.max_reply_tokens is not None:
            budget = cast(dict[str, object], doc["budget"])
            budget["max_reply_tokens"] = self.max_reply_tokens
        if self.hold_output_tokens is not None:
            budget = cast(dict[str, object], doc["budget"])
            budget["hold_output_tokens"] = self.hold_output_tokens
        if self.service_tier is not None:
            budget = cast(dict[str, object], doc["budget"])
            budget["service_tier"] = self.service_tier
        if self.file_prices:
            budget = cast(dict[str, object], doc["budget"])
            budget["file_prices"] = {
                provider: {m: price_json(p) for m, p in rows} for provider, rows in self.file_prices
            }
        if self.file_fees:
            budget = cast(dict[str, object], doc["budget"])
            budget["file_fees"] = {provider: dict(fees) for provider, fees in self.file_fees}
        if self.renames:
            doc["renames"] = dict(self.renames)
        if self.record:
            doc["record"] = True
        if self.probe:
            doc["probe"] = True
        if self.elapsed_s:
            doc["elapsed_s"] = self.elapsed_s
        if self.scrub:
            doc["scrub"] = list(self.scrub)
        if self.ids_key:
            doc["ids_key"] = self.ids_key
        if self.service:
            doc["service"] = True
            doc["record_grace_s"] = self.record_grace_s
            doc["background_real"] = list(self.background_real)
        if self.writes:
            doc["writes"] = list(self.writes)
        if self.evaluator:
            doc["evaluator"] = self.evaluator
        return doc

    @staticmethod
    def from_json(data: object) -> "Plan":
        """Read a plan sent by the control server. A bad plan raises ValueError."""
        doc = obj(data)
        if doc.get("v") != PLAN_VERSION:
            raise ValueError(f"plan version {doc.get('v')!r} is not {PLAN_VERSION}")
        mocks = tuple(mock_from(m) for m in map(obj, items(doc, "mocks")))
        faults = tuple(fault_from(f) for f in map(obj, items(doc, "faults")))
        limit = number(doc, "time_limit_s")
        budget = obj(doc.get("budget", {}))
        prices = tuple(
            (model, price_from(obj(p))) for model, p in obj(budget.get("prices", {})).items()
        )
        file_prices = tuple(
            (provider, tuple((model, price_from(obj(p))) for model, p in obj(rows).items()))
            for provider, rows in obj(budget.get("file_prices", {})).items()
        )
        file_fees = tuple(
            (provider, tuple((fee, number(obj(fees), fee)) for fee in obj(fees)))
            for provider, fees in obj(budget.get("file_fees", {})).items()
        )
        hosts = tuple(
            ModelHost(string(h, "host"), string(h, "provider"))
            for h in map(obj, items(doc, "model_hosts"))
        )
        registry_for(listed_hosts(hosts))  # a provider this SDK does not know is a bad plan
        reserve = int(number(budget, "reserve_output_tokens"))
        limit_usd = None if budget.get("limit_usd") is None else number(budget, "limit_usd")
        elapsed = number(doc, "elapsed_s") if "elapsed_s" in doc else 0.0
        if not elapsed >= 0:  # NaN too: a negative age would stretch the time limit
            raise ValueError("plan elapsed_s is negative")
        scrub = tuple(str(value) for value in items(doc, "scrub")) if "scrub" in doc else ()
        grace = number(doc, "record_grace_s") if "record_grace_s" in doc else 0.0
        if not 0 <= grace <= MAX_GRACE_S:
            raise ValueError("plan record_grace_s is out of range")
        return Plan(
            run=string(doc, "run"),
            test=string(doc, "test"),
            row=string(doc, "row"),
            mocks=mocks,
            faults=faults,
            tools=tuple(str(t) for t in items(doc, "tools")),
            real=tuple(str(r) for r in items(doc, "real")),
            time_limit_s=limit,
            renames=tuple((k, str(v)) for k, v in obj(doc.get("renames", {})).items()),
            model_hosts=hosts,
            budget_usd=limit_usd,
            reserve_output_tokens=reserve,
            max_reply_tokens=None
            if budget.get("max_reply_tokens") is None
            else int(number(budget, "max_reply_tokens")),
            hold_output_tokens=None
            if budget.get("hold_output_tokens") is None
            else int(number(budget, "hold_output_tokens")),
            prices=prices,
            file_prices=file_prices,
            file_fees=file_fees,
            service_tier=None
            if budget.get("service_tier") is None
            else string(budget, "service_tier"),
            children=doc.get("children") is True,
            record=doc.get("record") is True,
            probe=doc.get("probe") is True,
            elapsed_s=elapsed,
            scrub=scrub,
            ids_key=string(doc, "ids_key") if "ids_key" in doc else "",
            service=doc.get("service") is True,
            record_grace_s=grace,
            background_real=tuple(str(r) for r in items(doc, "background_real"))
            if "background_real" in doc
            else (),
            writes=tuple(str(w) for w in items(doc, "writes")) if "writes" in doc else (),
            evaluator=string(doc, "evaluator") if "evaluator" in doc else "",
        )


def price_json(price: Rates) -> dict[str, object]:
    doc: dict[str, object] = {"input": price.input, "output": price.output}
    optional = {
        "cached_input": price.cached_input,
        "cache_write_30m": price.cache_write_30m,
        "cache_write_12h": price.cache_write_12h,
        "cache_write_5m": price.cache_write_5m,
        "cache_write_1h": price.cache_write_1h,
    }
    doc.update({key: rate for key, rate in optional.items() if rate is not None})
    doc.update(dict(price.fees))
    if price.tiers:
        doc["tiers"] = {tier: price_json(rates) for tier, rates in price.tiers}
    if price.long is not None:
        doc["long"] = {**price_json(price.long), "above": price.above}
    return doc


def price_from(doc: dict[str, object]) -> Rates:
    def rate(key: str) -> float | None:
        return None if doc.get(key) is None else number(doc, key)

    longer = doc.get("long")
    return Rates(
        number(doc, "input"),
        number(doc, "output"),
        rate("cached_input"),
        rate("cache_write_30m"),
        rate("cache_write_12h"),
        tuple((tier, price_from(obj(p))) for tier, p in obj(doc.get("tiers", {})).items()),
        above=None if longer is None else int(number(obj(longer), "above")),
        long=None if longer is None else price_from(obj(longer)),
        cache_write_5m=rate("cache_write_5m"),
        cache_write_1h=rate("cache_write_1h"),
        fees=tuple((key, number(doc, key)) for key in FEE_KEYS if doc.get(key) is not None),
    )


def tools_text(tools: tuple[str, ...], renames: tuple[tuple[str, str], ...]) -> str:
    """The tools list for SCRIMMAGE_TOOLS: path, or path=name when the model sees another name."""
    names = dict(renames)
    return ",".join(f"{p}={names[p]}" if p in names else p for p in tools)


def tools_from(text: str) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
    """SCRIMMAGE_TOOLS back as a plan's tools and renames."""
    entries = [entry.partition("=") for entry in text.split(",") if entry]
    return (
        tuple(path for path, _, _ in entries),
        tuple((path, name) for path, _, name in entries if name),
    )


def no_plan(run: str, why: str) -> Plan:
    """What a child holds when it cannot get its plan. RunState refuses each call on it."""
    return Plan(run, "unknown", "unknown", (), (), (), (), math.inf, unavailable=why)


@dataclass(frozen=True)
class Row:
    """One row of a test: the baseline, or the mocks plus exactly one fault."""

    test: Test
    name: str
    fault: Fault | None

    @property
    def rules(self) -> Rules:
        return self.test.rules_for(self.fault)


def mock_json(mock: Mock) -> dict[str, object]:
    doc = plain_mock_json(mock)
    if mock.recorded:
        doc["recorded"] = True
    if mock.args is not None:
        doc["args"] = mock.args
    return doc


def plain_mock_json(mock: Mock) -> dict[str, object]:
    if mock.returns_from is not None:
        return {"call": mock.call, "returns_from": mock.returns_from}
    if labels.kind_of(mock.call) != "http":
        doc: dict[str, object] = {"call": mock.call, "returns": mock.returns}
        if mock.type is not None:
            doc["type"] = mock.type
        return doc
    doc = {"call": mock.call, "status": mock.status}
    for key, value in (
        ("method", mock.method),
        ("path", mock.path),
        ("json", mock.json),
        ("text", mock.text),
    ):
        if value is not None:
            doc[key] = value
    if mock.headers:
        doc["headers"] = dict(mock.headers)
    return doc


def mock_from(doc: dict[str, object]) -> Mock:
    call = string(doc, "call")
    recorded = doc.get("recorded") is True
    if "returns_from" in doc and (
        labels.kind_of(call) != "tool" or "returns" in doc or "type" in doc
    ):
        raise ValueError("plan mock returns_from: only on a tool mock, with no returns or type")
    if labels.kind_of(call) != "http":
        args = None if doc.get("args") is None else obj(doc["args"])
        if (made := optional(doc, "returns_from")) is not None:
            return Mock(call, None, None, recorded=recorded, args=args, returns_from=made)
        return Mock(call, doc["returns"], optional(doc, "type"), recorded=recorded, args=args)
    return Mock(
        call,
        None,
        None,
        optional(doc, "method"),
        optional(doc, "path"),
        int(number(doc, "status")),
        tuple((k, str(v)) for k, v in obj(doc.get("headers", {})).items()),
        doc.get("json"),
        optional(doc, "text"),
        recorded,
    )


def fault_json(fault: Fault) -> dict[str, object]:
    doc: dict[str, object] = {"call": fault.call, "do": fault.do, "when": fault.when}
    for key, value in (
        ("raises", fault.raises),
        ("method", fault.method),
        ("path", fault.path),
        ("model", fault.model),
        ("text", fault.text),
        ("find", fault.find),
        ("retry_after", fault.retry_after),
        ("form", fault.form),
        ("tool", fault.tool),
    ):
        if value is not None:
            doc[key] = value
    if fault.as_error:
        doc["as_error"] = True
    return doc


def fault_from(doc: dict[str, object]) -> Fault:
    """A plan's fault, refused when this SDK cannot run it as the runner meant it."""
    unknown = sorted(set(doc) - PLAN_FAULT_KEYS)
    if unknown:
        raise ValueError(f"plan fault key {unknown[0]!r} is not one this scrimmage knows")
    do, when = string(doc, "do"), string(doc, "when")
    if word_problem(do) is not None:
        raise ValueError(f"plan fault {do!r} is not a fault this scrimmage runs")
    if not SCHEDULE.fullmatch(when):
        raise ValueError(f"plan schedule {when!r} is not one this scrimmage runs")
    retry = doc.get("retry_after")  # null is none, as for the optional keys
    if retry is not None and (problem := retry_after_problem(do, retry)):
        raise ValueError(f"plan fault retry_after: {problem}")
    form = doc.get("form")
    if form is not None and (problem := form_problem(do, form)):
        raise ValueError(f"plan fault form: {problem}")
    tool = doc.get("tool")
    if tool is not None and (problem := tool_problem(do, tool)):
        raise ValueError(f"plan fault tool: {problem}")
    return Fault(
        string(doc, "call"),
        do,
        when,
        optional(doc, "raises"),
        optional(doc, "method"),
        optional(doc, "path"),
        model=optional(doc, "model"),
        text=optional(doc, "text"),
        find=optional(doc, "find"),
        retry_after=cast(int | None, retry),
        form=cast(str | None, form),
        tool=cast(str | None, tool),
        as_error=as_error_in(doc),
    )


def as_error_in(doc: dict[str, object]) -> bool:
    value = doc.get("as_error", False)
    if not isinstance(value, bool):
        raise ValueError("plan fault as_error is not true or false")
    return value


def rows(config: Config) -> list[Row]:
    out: list[Row] = []
    for test in config.tests:
        out.append(Row(test, "baseline", None))
        out += [Row(test, f"fault {i}", f) for i, f in enumerate(test.faults, 1)]
    return out


def plan_for(config: Config, row: Row, run: str) -> Plan:
    from secrets import token_hex  # here, so importing the command line loads nothing for it

    return Plan(
        run=run,
        test=row.test.name,
        row=row.name,
        mocks=row.test.mocks,
        faults=() if row.fault is None else (row.fault,),
        tools=config.agent.tools,
        real=config.agent.real,
        time_limit_s=config.agent.run_timeout,
        renames=config.agent.renames,
        model_hosts=config.agent.model_hosts,
        budget_usd=config.agent.max_cost_usd,
        reserve_output_tokens=config.agent.reserve_output_tokens,
        max_reply_tokens=config.agent.max_reply_tokens,
        hold_output_tokens=config.agent.hold_output_tokens,
        prices=config.agent.prices,
        file_prices=()
        if config.team_prices is None
        else tuple((p, s.models) for p, s in config.team_prices.sections),
        file_fees=()
        if config.team_prices is None
        else tuple((p, s.fees) for p, s in config.team_prices.sections if s.fees),
        service_tier=config.agent.service_tier,
        children=config.agent.children,
        scrub=config.scrub,
        ids_key=token_hex(16),
        service=bool(config.agent.service),
        record_grace_s=config.agent.record_grace_s if config.agent.service else 0.0,
        background_real=config.agent.background_real,
        writes=config.agent.writes or (),
        evaluator=config.agent.evaluator or "",
    )


def obj(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("expected an object")
    return {str(k): v for k, v in cast(dict[object, object], value).items()}


def items(doc: dict[str, object], key: str) -> list[object]:
    value = doc.get(key)
    if not isinstance(value, list):
        raise ValueError(f"plan {key} is not a list")
    return list(cast(list[object], value))


def string(doc: dict[str, object], key: str) -> str:
    value = doc.get(key)
    if not isinstance(value, str):
        raise ValueError(f"plan {key} is not text")
    return value


def number(doc: dict[str, object], key: str) -> float:
    value = doc.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"plan {key} is not a number")
    return float(value)


def optional(doc: dict[str, object], key: str) -> str | None:
    return None if doc.get(key) is None else string(doc, key)
