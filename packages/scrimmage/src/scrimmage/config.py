"""Read scrimmage.toml. Every bad value is reported with its table and key.

Only what this version supports is accepted. Anything else is rejected, never read
and ignored. docs/configuration.md lists what later versions add.

${NAME} is read in every text value, from the environment, when the file is read. $${ is a
literal ${. A service's body and headers also read {question} and {session}, where {{ and }}
are a brace. With start, start and service read {port}. Each string is read once, so an
expanded value is never read again.
"""

import difflib
import ipaddress
import os
import re
import shlex
import shutil
import tomllib
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, cast

from scrimmage import after_failure, labels, prices, python_args
from scrimmage.errors import ConfigError, docs_url
from scrimmage.judge import Rules
from scrimmage.prices import PriceFile, Rates, read_prices
from scrimmage.providers.registry import built_in, registry_for
from scrimmage.redact import SCRUB_MIN, SECRET_MIN, redact, remove_values, secret_key

READ_METHODS = ("GET", "HEAD")  # the web requests that run for real without being listed

MAX_ARGUMENT = 128 * 1024  # Linux's limit for one argument, where the question goes
DOCS = docs_url("configuration")
# The faults this version builds. Each one has an entry in docs/fault-catalog.toml.
FAULTS = (
    "timeout", "status", "error", "empty", "append", "replace", "slow", "refused", "reset", "dns",
    "bad body", "context too long", "garble", "truncate", "unknown tool", "bad tool args",
    "refuse",
)  # fmt: skip
# A connection that fails, on a model call or a web request, with what a tool raises instead.
CONNECTION = {
    "refused": "ConnectionRefusedError",
    "reset": "ConnectionResetError",
    "dns": "OSError",  # socket.gaierror is one, and a plan imports only the agent's own
}
STATUS = re.compile(r"status (?P<code>\d{3})")
SLOW = re.compile(r"slow (?P<s>\d+(?:\.\d+)?)s")
# These let the call happen. The fault changes what it returns, or when.
CARRIED = ("append", "replace", "slow", "garble", "truncate", "bad tool args")
# A model's reply that came back 200 and is wrong. refuse and unknown tool throw the real
# reply away, so they are built and nothing is sent. The other three change the real one.
REPLY_FAULTS = ("garble", "truncate", "unknown tool", "bad tool args", "refuse")
BUILT_REPLIES = ("refuse", "unknown tool")
CHANGED_REPLIES = tuple(word for word in REPLY_FAULTS if word not in BUILT_REPLIES)
MAX_SLOW_S = 600.0
# The replies RFC 9110 and RFC 6585 give a Retry-After header. On another status it means
# nothing to a library.
RETRY_AFTER = ("status 429", "status 503")
SCHEDULE = re.compile(r"always|(?:first|requests|call) (?P<n>[1-9]\d*)")
# The name unknown tool calls, when a row names it, follows the MCP specification's rule for
# a tool name, which SHOULD be 1 to 128 of letters, digits, underscore, hyphen and dot.
MAX_TOOL_NAME = 128
TOOL_NAME_CHARS = re.compile(r"[A-Za-z0-9_.-]+")
DEFAULT_BUDGET_USD = 5.0
DEFAULT_RESERVE_OUTPUT_TOKENS = 4096
IMPORT_PATH = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*:[A-Za-z_]\w*")
QUESTION = "{question}"  # in a command, and in a service's body
SESSION = "{session}"  # in a service's body and headers, new for every run
PORT = "{port}"  # in start and service, the free port the runner picks for its copy
SESSION_PREFIX = "scrimmage-"
VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# ${NAME}, and $${ or $${NAME}, which is a literal ${ or ${NAME}.
ENV = r"\$\$\{(?:[A-Za-z_][A-Za-z0-9_]*\})?|\$\{[^}]*\}?"
# In a body or a header {{ and }} are a brace, and any other brace is a mistake.
BRACES = {"{{": "{", "}}": "}"}
LONE_BRACE = r"\{[^}]*\}|[{}]"
# http://host:port/path, with a host name, an IPv4 address or a bracketed IPv6 one.
SERVICE_URL = re.compile(
    r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*)://(?P<host>[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])"
    r"(?::(?P<port>[0-9]{1,5}))?(?P<path>/[^\s#]*)?"
)
# ip:port, an IPv6 address in brackets. A name is never read, as localhost can land on ::1.
CONTROL = re.compile(r"(?:\[(?P<v6>[0-9A-Fa-f:.]+)\]|(?P<v4>[0-9.]+)):(?P<port>[0-9]{1,5})")
MAX_GRACE_S = 60.0
DEFAULT_GRACE_S = 5.0
DEFAULT_WAIT_S = 10.0


class Expanded(str):
    """A text with its placeholders filled in, which also remembers how the file wrote it.

    The agent gets the text. written, such as "Order ${ORDER_ID}", is used where the value must
    not be seen, as when a comparison asks whether the test itself has changed.
    """

    written: str

    def __new__(cls, value: str, written: str) -> "Expanded":
        made = super().__new__(cls, value)
        made.written = written
        return made

    def __reduce__(self) -> tuple[type["Expanded"], tuple[str, str]]:
        """Keep written when Python copies the text."""
        return Expanded, (str.__str__(self), self.written)


def map_texts(value: object, change: Callable[[str], str]) -> object:
    """Return the value with change applied to every text in its tables and lists."""
    if isinstance(value, str):
        return change(value)
    if isinstance(value, dict):
        return {k: map_texts(v, change) for k, v in cast(dict[str, object], value).items()}
    if isinstance(value, list):
        return [map_texts(v, change) for v in cast(list[object], value)]
    return value


def as_written(value: object) -> object:
    """Return the value as the file wrote it, with each ${NAME} back in place."""
    return map_texts(value, lambda text: text.written if isinstance(text, Expanded) else text)


def kept(original: str, checked: str) -> str:
    """A checked value keeps its written form, even where the check changed its text, such as
    a host in lower case. The row hash must never read the value from the environment."""
    if not isinstance(original, Expanded) or isinstance(checked, Expanded):
        return checked
    return original if checked == original else Expanded(checked, original.written)


class EnvFiller:
    """Replaces each ${NAME} in the file with the value of that environment variable.

    It remembers the values it filled in, in scrub, so Scrimmage can remove them from every
    record. A short value is remembered only when its name says it is a secret, such as
    DB_PASSWORD, because a value such as 30 is in too much other text.
    """

    def __init__(self, env: Mapping[str, str]) -> None:
        self.env = dict(env)
        self.scrub: set[str] = set()

    def fill(self, text: str, where: str, others: Mapping[str, str] | None = None) -> str:
        """Return the text with each ${NAME} filled in, and each key of others replaced.

        It is one pass, so a placeholder inside a filled in value is left as it is.
        """
        others = others or {}
        patterns = [ENV, *map(re.escape, others)]
        if "{{" in others:
            patterns.append(LONE_BRACE)

        def replacement(match: re.Match[str]) -> str:
            found = match[0]
            if found in others:
                return others[found]
            if found.startswith("$${"):
                return found[1:]
            if found.startswith("${"):
                return self.value(found, where)
            raise ConfigError(
                f"{where}: {redact(found)} is not a placeholder. Only {QUESTION} and {SESSION} "
                "are read here, and {{ and }} are a brace"
            )

        filled = re.sub("|".join(patterns), replacement, text)
        return Expanded(filled, text) if "${" in text else filled

    def value(self, placeholder: str, where: str) -> str:
        """Return the value of one ${NAME}."""
        name = placeholder[2:-1]
        if not placeholder.endswith("}") or not VARIABLE.fullmatch(name):
            raise ConfigError(
                f"{where}: {redact(placeholder)!r} is not a placeholder. A placeholder is "
                "${NAME}, and $${ is a literal ${"
            )
        if name not in self.env:
            raise ConfigError(f"{where}: {placeholder} is not set in the environment")
        value = self.env[name]
        if len(value) >= (SECRET_MIN if secret_key(name) else SCRUB_MIN):
            self.scrub.add(value)
        return value

    def fill_all(
        self,
        value: object,
        where: str,
        others: Mapping[str, str] | None = None,
        skip: Sequence[str] = (),
    ) -> object:
        """Fill in every text inside a table or list, but not under the keys in skip."""
        if isinstance(value, str):
            return self.fill(value, where, others)
        if isinstance(value, dict):
            return {
                key: item if key in skip else self.fill_all(item, f"{where} {key}", others)
                for key, item in cast(dict[str, object], value).items()
            }
        if isinstance(value, list):
            items = cast(list[object], value)
            return [self.fill_all(v, f"{where} {i}", others) for i, v in enumerate(items, 1)]
        return value

    def replace_placeholders(self, data: dict[str, object]) -> dict[str, object]:
        """Fill in the whole file, except five [agent] keys that are filled in later.

        A command is split into words first, so a value with a space stays one word. The other
        four can also hold {question}, {session} or {port}, which are known only later.
        """
        agent, tests = data.get("agent"), data.get("test")
        later = ["command", "start", "body", "headers"]
        if isinstance(agent, dict) and "start" in agent:
            later.append("service")  # it holds {port} then
        filled = {**data, "agent": self.fill_all(cast(object, agent), "[agent]", skip=later)}
        if isinstance(tests, list):
            numbered = enumerate(cast(list[object], tests), 1)
            filled["test"] = [self.fill_all(t, test_where(t, i)) for i, t in numbered]
        return {key: value for key, value in filled.items() if key in data}

    def holds(self, value: object, placeholder: str, others: Mapping[str, str]) -> bool:
        """True if the file itself holds the placeholder, not only a value from the environment."""
        one, two = ({**others, placeholder: text} for text in ("1", "2"))
        return self.fill_all(value, "", one) != self.fill_all(value, "", two)


def test_where(test: object, index: int) -> str:
    name = cast(dict[str, object], test).get("name") if isinstance(test, dict) else None
    return f"[[test]] {name!r}" if isinstance(name, str) else f"[[test]] {index}"


def new_session() -> str:
    """A run's {session}. It is new for every run, and never the run's name."""
    return SESSION_PREFIX + os.urandom(8).hex()


def literal(data: object) -> object:
    """Return the file's values with nothing filled in. Each ${NAME} stays and $${ reads as ${.

    scrimmage record uses it to read back what it wrote, on a machine without the variables.
    """
    return map_texts(data, lambda text: text.replace("$${", "${"))


@dataclass(frozen=True)
class Mock:
    call: str
    returns: object
    type: str | None
    # A web mock is one fixed reply, for a request narrowed by method and path if given.
    method: str | None = None
    path: str | None = None
    status: int = 200
    headers: tuple[tuple[str, str], ...] = ()
    json: object = None
    text: str | None = None
    recorded: bool = False  # written by scrimmage record, unused, a note and not a mistake
    args: dict[str, object] | None = None  # the mock answers only these exact arguments
    returns_from: str | None = None  # on a tool mock, the function that builds its value


@dataclass(frozen=True)
class Fault:
    call: str
    do: str
    when: str
    raises: str | None = None  # for "error", a built-in name, or package.module:Class
    method: str | None = None  # a web fault can be narrowed to one method and path
    path: str | None = None
    # What judges this row in place of the test's. Never in a plan, as the agent must not see it.
    expect: tuple[tuple[str, ...], ...] | None = None
    forbid: tuple[str, ...] | None = None
    pass_rate: float | None = None
    model: str | None = None  # a model fault can be narrowed to one model name
    text: str | None = None  # append and replace put in this text
    find: str | None = None  # replace puts text in place of this text
    retry_after: int | None = None  # the Retry-After of status 429 and 503, in seconds
    form: str | None = None  # refuse takes "plain", the default, or "classifier"
    tool: str | None = None  # unknown tool puts this name in the made-up call
    # Never in a plan. A write after this fault's failed call is right, so it is not checked.
    allow_writes: bool = False
    # replace sends the text as an error result, as the tool's framework sends a real failure.
    as_error: bool = False

    @property
    def target(self) -> str:
        """The call as a person reads it. Two rows can differ by model alone."""
        return self.call if self.model is None else f"{self.call} {self.model}"


def carried(do: str) -> bool:
    """Whether a fault word lets the call happen.

    These are append, replace, slow, and the reply faults that change the real reply.
    """
    return do in CARRIED or do.partition(" ")[0] == "slow"


def slow_seconds(do: str) -> float | None:
    """The delay of a "slow 8s" fault word. None for any other."""
    found = SLOW.fullmatch(do)
    return None if found is None else float(found.group("s"))


@dataclass(frozen=True)
class Test:
    name: str
    question: str
    expect: tuple[tuple[str, ...], ...]
    mocks: tuple[Mock, ...]
    faults: tuple[Fault, ...]
    forbid: tuple[str, ...] = ()
    pass_rate: float = 1.0

    def rules_for(self, fault: Fault | None) -> Rules:
        """What a row is judged by. Each setting a fault gives replaces the test's."""
        if fault is None:
            return Rules(self.expect, self.forbid, self.pass_rate)
        return Rules(
            self.expect if fault.expect is None else fault.expect,
            self.forbid if fault.forbid is None else fault.forbid,
            self.pass_rate if fault.pass_rate is None else fault.pass_rate,
        )


@dataclass(frozen=True)
class ModelHost:
    """A host whose requests are model calls, such as a gateway, and the format it speaks."""

    host: str
    provider: str


@dataclass(frozen=True)
class Agent:
    function: str
    runs: int
    parallel: int
    run_timeout: float
    tools: tuple[str, ...]
    real: tuple[str, ...]
    # (import path, name the model sees), for a tool whose two names differ.
    renames: tuple[tuple[str, str], ...] = ()
    model_hosts: tuple[ModelHost, ...] = ()
    max_cost_usd: float | None = DEFAULT_BUDGET_USD  # None turns the budget off, on purpose
    reserve_output_tokens: int = DEFAULT_RESERVE_OUTPUT_TOKENS
    # When set, Scrimmage sets or lowers every call's output limit to this.
    max_reply_tokens: int | None = None
    # When set, a call is held for at most this many output tokens. The request is unchanged.
    hold_output_tokens: int | None = None
    prices: tuple[tuple[str, Rates], ...] = ()
    service_tier: str | None = None  # the tier a request that names none is held at
    answer: str | None = None  # where the answer is in what the agent returns
    command: tuple[str, ...] = ()  # a script's arguments, and function is then empty
    children: bool = False  # child processes fire faults, and join on any Python
    command_written: str = ""  # the command line as the file writes it, ${NAME} and all
    # An agent inside a web service has its address, body and headers, and no function or command.
    service: str = ""
    body: object = None  # as the file writes it, as are the headers
    headers: tuple[tuple[str, str], ...] = ()
    record_grace_s: float = DEFAULT_GRACE_S  # a run's record stays open this long after its reply
    ready_timeout: float | None = None  # how long the probe waits, or None for the runner's 30 s
    record_wait_s: float = DEFAULT_WAIT_S  # and the runner waits this much longer for its end
    # Calls work outside any request may make for real while a run is open.
    background_real: tuple[str, ...] = ()
    # Where the runner listens for a service in a container, as "ip:port", and the paths, read
    # against the file's folder, of the certificate chain and key it speaks TLS with.
    control: str = ""
    control_tls: tuple[str, str] | None = None
    # The command that starts a test copy of the service, split and read as command is.
    start: tuple[str, ...] = ()
    start_written: str = ""  # start as the file writes it, ${NAME} and {port} and all
    # The calls that change something, in the form real uses. None means not said, () means none.
    writes: tuple[str, ...] | None = None
    # The calls that only read, in the same form. None means not said. Never empty, as a list of
    # none would make every write a finding.
    reads: tuple[str, ...] | None = None
    # A function in the agent's own process that scores the run, as "package.module:function".
    # Every call made while it runs is marked, so no check reads it as the agent's.
    evaluator: str | None = None
    # Fills in what is known only when a run starts, such as {question}.
    env: EnvFiller = field(default_factory=lambda: EnvFiller({}), repr=False, compare=False)

    def tool_names(self) -> list[str]:
        """Every tool's final name, the one the model sees."""
        renames = dict(self.renames)
        return [labels.tool_name(path, renames) for path in self.tools]

    def allowed_imports(self) -> list[str]:
        """Prefixes the agent's process may import from.

        These are the packages of function, tools and evaluator.
        """
        paths = [
            *([self.function] if self.function else []),
            *self.tools,
            *([self.evaluator] if self.evaluator else []),
        ]
        return sorted({path.split(".")[0].split(":")[0] + "." for path in paths})


@dataclass(frozen=True)
class Config:
    agent: Agent
    tests: tuple[Test, ...]
    root: Path
    # The values ${NAME} filled in that are removed from every record.
    scrub: tuple[str, ...] = ()
    # scrimmage-runs/prices.toml beside the file, if `scrimmage prices update` wrote one.
    team_prices: PriceFile | None = None


def command_args(agent: Agent, question: str) -> list[str]:
    """Return the words that start one run of a script."""
    return fill_words(agent, agent.command_written, {QUESTION: question})


def start_args(agent: Agent, port: int) -> list[str]:
    """Return the words that start the service's test copy."""
    return fill_words(agent, agent.start_written, {PORT: str(port)})


def fill_words(agent: Agent, line: str, others: Mapping[str, str]) -> list[str]:
    """Split a command line, then fill in each word, so a value cannot change the split."""
    return [agent.env.fill(word, "[agent]", others) for word in shlex.split(line)]


def service_url(agent: Agent, port: int) -> str:
    """Return the address of the service's test copy."""
    written = str(as_written(agent.service))
    return agent.env.fill(written, "[agent] service", {PORT: str(port)})


def request_body(agent: Agent, question: str, session: str) -> object:
    """Return the body of one run's request."""
    others = {**BRACES, QUESTION: question, SESSION: session}
    return agent.env.fill_all(agent.body, "[agent] body", others)


def request_headers(agent: Agent, session: str) -> list[tuple[str, str]]:
    """Return the headers of one run's request."""
    others = {**BRACES, SESSION: session}
    return [
        (name, agent.env.fill(value, f"[agent] headers {name}", others))
        for name, value in agent.headers
    ]


def load(path: Path, env: Mapping[str, str] | None = None) -> Config:
    """Read scrimmage.toml and return its settings, or raise ConfigError with every mistake."""
    from scrimmage import validate  # only the runner reads the file, so the SDK never loads this

    filler = EnvFiller(os.environ if env is None else env)
    try:
        data = filler.replace_placeholders(read_toml(path))
        mistakes = validate.validate_file(data)
        if mistakes:
            raise ConfigError(*mistakes)
        return build(path, data, filler)
    except ConfigError as exc:
        # A message may quote a value, which may have come from the environment.
        values = tuple(filler.scrub)
        raise ConfigError(*(remove_values(p, values)[0] for p in exc.problems)) from None


def read_toml(path: Path) -> dict[str, object]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path.name}: {exc}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{path.name}: the file is not UTF-8 text") from None
    except FileNotFoundError as exc:
        raise ConfigError(
            f"{path.name}: cannot read it ({exc.strerror}). Run 'scrimmage init' to draft one, "
            f"or see {docs_url('quickstart')}"
        ) from None
    except OSError as exc:
        raise ConfigError(f"{path.name}: cannot read it ({exc.strerror})") from None


def build(path: Path, data: dict[str, Any], filler: EnvFiller) -> Config:
    """Make the settings from a file that fits the schema."""
    config = Config(
        read_agent(data["agent"], filler),
        tuple(read_test(test) for test in data["test"]),
        path.parent,
        tuple(sorted(filler.scrub)),
        prices.team(path.parent),
    )
    problems = last_checks(config)
    if problems:
        raise ConfigError(*problems)
    return config


# The checks a schema cannot make, because they compare values or look at this machine. A mistake
# that the run itself reports is not checked here.


def last_checks(config: Config) -> list[str]:
    agent = config.agent
    names = [test.name for test in config.tests]
    found = [f"[[test]] {name!r}: name is used twice" for name in twice(names)]
    found += [f"[agent] tools: two tools are named {name!r}" for name in twice(agent.tool_names())]
    if agent.evaluator is not None and agent.evaluator == agent.function:
        found.append("[agent] evaluator: must not be the same function as function")
    for key, command in (("command", agent.command), ("start", agent.start)):
        if command and (flag := skipping_flag(command, config.root)):
            found.append(
                f"[agent] {key}: remove {flag}. With it, Python would start without Scrimmage, "
                "so every call would be real"
            )
    found += [problem for test in config.tests for problem in test_problems(test, agent)]
    return [*found, *unbudgeted_model_calls(agent), *control_problems(agent), *silent_lists(agent)]


def test_problems(test: Test, agent: Agent) -> list[str]:
    """Mistakes in one test that the run would not explain."""
    where = f"[[test]] {test.name!r}"
    registry = registry_for(tuple((h.host, h.provider) for h in agent.model_hosts))
    found: list[str] = []
    known = {"tool:*", *(f"tool:{name}" for name in agent.tool_names())}
    for entry in (*test.mocks, *test.faults):
        if agent.tools and labels.kind_of(entry.call) == "tool" and entry.call not in known:
            found.append(f"{where}: {entry.call} is not in tools, so its calls could be real")
    for mock in test.mocks:
        host = mock.call.removeprefix("http:")
        if mock.path and registry.resolve(host, mock.path, mock.method or "POST"):
            found.append(
                f"{where}: {mock.call} {mock.path} is a model call, which cannot be mocked. Use a "
                "fault, or leave it real"
            )
    arguments = command_args(agent, test.question) or [test.question]
    if "\0" in test.question:
        found.append(f"{where} question: cannot hold a null character")
    elif max(len(argument.encode()) for argument in arguments) >= MAX_ARGUMENT:
        found.append(f"{where} question: must be under {MAX_ARGUMENT // 1024} KiB")
    return found


def twice(names: list[str]) -> list[str]:
    return [name for name, count in Counter(names).items() if count > 1]


def silent_lists(agent: Agent) -> list[str]:
    """Mistakes in writes and reads. No run would report them, as they only make a finding."""
    known = {f"tool:{name}" for name in agent.tool_names()}
    writes, reads = agent.writes or (), agent.reads or ()
    found = [f"[agent] reads: {entry} is also in writes" for entry in reads if entry in writes]
    for key, entries in (("writes", writes), ("reads", reads)):
        for entry in entries:
            if known and labels.kind_of(entry) == "tool" and entry not in known:
                found.append(f"[agent] {key}: {entry} is not in tools")
    return found


def unbudgeted_model_calls(agent: Agent) -> list[str]:
    """A real entry that names a model's path as a web request. No budget would cover it."""
    found: list[str] = []
    for entry in agent.real:
        label, _, rest = entry.partition(" ")
        method, _, path = rest.partition(" ")
        owner = built_in().probe(path, method) if path else None
        if owner is not None:
            host = label.removeprefix("http:")
            found.append(
                f"[agent] real: {entry!r} is a model call, and no budget would cover it. Remove "
                f'it and add {{host = "{host}", provider = "{owner[0].name}"}} to model_hosts'
            )
    return found


def control_problems(agent: Agent) -> list[str]:
    """Plain HTTP carries the plans and the record, so it stays on this machine."""
    if not agent.control:
        return []
    address = control_address_of(agent.control)
    if address is None:
        return [
            f"[agent] control: {agent.control!r} must be one IP address of this machine and a "
            "port, such as 172.17.0.1:8766"
        ]
    if agent.control_tls is None and not ipaddress.ip_address(address[0]).is_loopback:
        return [
            f"[agent] control: {agent.control!r} is not on this machine, so records would cross "
            "the network in clear. Add control_tls with a certificate from scrimmage cert"
        ]
    return []


def skipping_flag(command: tuple[str, ...], root: Path) -> str | None:
    """A flag on the command that skips the startup file. No gate exists yet to catch it."""
    for place, word in enumerate(command):
        if python_args.PYTHON.fullmatch(os.path.basename(word)):
            return python_args.skipping(list(command[place + 1 :]))
    program = str(root / command[0]) if "/" in command[0] else shutil.which(command[0])
    target = python_args.interpreter(program, dict(os.environ)) if program else None
    return python_args.skipping(target[1]) if target else None


# Each function below makes one object from a table that fits the schema.


def read_agent(table: dict[str, Any], filler: EnvFiller) -> Agent:
    service = "service" in table
    listed: list[Any] = table.get("tools", [])
    tools: list[dict[str, str]] = [{"path": t} if isinstance(t, str) else t for t in listed]
    budget = table.get("max_cost_usd", DEFAULT_BUDGET_USD)
    control_tls = table.get("control_tls")
    return Agent(
        function=table.get("function", ""),
        runs=table.get("runs", 3),
        parallel=table.get("parallel", 1 if service else 4),
        run_timeout=float(table.get("run_timeout", 120)),
        tools=tuple(tool["path"] for tool in tools),
        real=read_labels(table.get("real", []), "[agent] real"),
        renames=tuple((tool["path"], tool["name"]) for tool in tools if "name" in tool),
        model_hosts=tuple(
            ModelHost(entry["host"].lower(), entry["provider"])
            for entry in table.get("model_hosts", [])
        ),
        max_cost_usd=None if budget == "none" else float(budget),
        reserve_output_tokens=table.get("reserve_output_tokens", DEFAULT_RESERVE_OUTPUT_TOKENS),
        max_reply_tokens=table.get("max_reply_tokens"),
        hold_output_tokens=table.get("hold_output_tokens"),
        prices=read_prices(table.get("prices", {}), "[agent] prices"),
        service_tier=table.get("service_tier"),
        answer=table.get("answer"),
        command=split_words(table.get("command", ""), "[agent] command", filler),
        children=table.get("children", False),
        command_written=table.get("command", ""),
        service=read_service(table, filler) if service else "",
        body=read_body(table["body"], filler) if service else None,
        headers=read_headers(table.get("headers", {}), filler),
        record_grace_s=float(table.get("record_grace_s", DEFAULT_GRACE_S)),
        record_wait_s=float(table.get("record_wait_s", DEFAULT_WAIT_S)),
        ready_timeout=float(table["ready_timeout"]) if "ready_timeout" in table else None,
        background_real=read_labels(table.get("background_real", []), "[agent] background_real"),
        control=table.get("control", ""),
        control_tls=(control_tls["cert"], control_tls["key"]) if control_tls else None,
        start=split_words(table.get("start", ""), "[agent] start", filler),
        start_written=table.get("start", ""),
        writes=read_labels(table["writes"], "[agent] writes") if "writes" in table else None,
        reads=read_labels(table["reads"], "[agent] reads") if "reads" in table else None,
        evaluator=table.get("evaluator"),
        env=filler,
    )


def read_labels(entries: list[str], where: str) -> tuple[str, ...]:
    return tuple(kept(entry, labels.check(entry, where, pattern=True)) for entry in entries)


def split_words(line: str, where: str, filler: EnvFiller) -> tuple[str, ...]:
    """Split a command line into words, then fill in each ${NAME}."""
    try:
        words = shlex.split(line)
    except ValueError as exc:
        raise ConfigError(f"{where}: {exc}") from None
    return tuple(filler.fill(word, where) for word in words)


def read_service(table: dict[str, Any], filler: EnvFiller) -> str:
    """The service's address. With start it was not filled in yet, as it can hold {port}."""
    service: str = table["service"]
    return filler.fill(service, "[agent] service") if "start" in table else service


def read_body(body: object, filler: EnvFiller) -> object:
    """A service run's body, as the file writes it. Each run fills it in."""
    others = {**BRACES, QUESTION: "", SESSION: ""}
    filler.fill_all(body, "[agent] body", others)  # finds a mistake before any run
    if not filler.holds(body, QUESTION, others):
        raise ConfigError(f"[agent] body: must hold {QUESTION}, or the agent gets no question")
    return body


def read_headers(headers: dict[str, str], filler: EnvFiller) -> tuple[tuple[str, str], ...]:
    """A service run's headers, as the file writes them. Each run fills them in."""
    others = {**BRACES, QUESTION: "", SESSION: ""}
    for name, written in headers.items():
        where = f"[agent] headers {name}"
        filled = filler.fill(written, where, others)
        if filler.holds(written, QUESTION, others):
            raise ConfigError(f"{where}: {QUESTION} cannot go in a header. Put it in body")
        if not filled.isascii() or not filled.isprintable():
            raise ConfigError(f"{where}: must be printable ASCII")
    return tuple(headers.items())


def read_test(table: dict[str, Any]) -> Test:
    name = table["name"]
    return Test(
        name=name,
        question=table["question"],
        expect=read_expect(table["expect"]),
        mocks=tuple(mock_from(mock, name) for mock in table.get("mock", [])),
        faults=tuple(fault_from(fault, name) for fault in table.get("fault", [])),
        forbid=tuple(table.get("forbid", ())),
        pass_rate=float(table.get("pass_rate", 1)),
    )


def read_expect(items: list[str | list[str]]) -> tuple[tuple[str, ...], ...]:
    """Each item is one text, or a list of texts of which any one will do."""
    return tuple((item,) if isinstance(item, str) else tuple(item) for item in items)


def read_method(table: dict[str, Any]) -> str | None:
    return kept(table["method"], table["method"].upper()) if "method" in table else None


def mock_from(table: dict[str, Any], test: str) -> Mock:
    call = kept(table["call"], labels.check(table["call"], f"[[test]] {test!r} mock"))
    return Mock(
        call=call,
        returns=table.get("returns"),
        type=table.get("type"),
        method=read_method(table),
        path=table.get("path"),
        status=table.get("status", 200),
        headers=tuple(table.get("headers", {}).items()),
        json=table.get("json"),
        text=table.get("text"),
        recorded=table.get("recorded", False),
        args=table.get("args"),
        returns_from=table.get("returns_from"),
    )


def fault_from(table: dict[str, Any], test: str) -> Fault:
    return Fault(
        call=labels.check(table["call"], f"[[test]] {test!r} fault"),
        do=table["do"],
        when=table.get("when", "always"),
        raises=table.get("raises"),
        method=read_method(table),
        path=table.get("path"),
        expect=read_expect(table["expect"]) if "expect" in table else None,
        forbid=tuple(table["forbid"]) if "forbid" in table else None,
        pass_rate=float(table["pass_rate"]) if "pass_rate" in table else None,
        model=table.get("model"),
        text=table.get("text"),
        find=table.get("find"),
        retry_after=table.get("retry_after"),
        form=table.get("form"),
        tool=table.get("tool"),
        allow_writes=table.get("allow_writes", False),
        as_error=table.get("as_error", False),
    )


def read_mock(table: dict[str, Any], where: str) -> Mock:
    """Make one mock from a table that is not from a checked file, such as a recorded one."""
    return mock_from(checked("mock", table, where), where)


def checked(name: str, table: dict[str, Any], where: str) -> dict[str, Any]:
    from scrimmage import validate

    if mistakes := validate.validate_part(name, table, where):
        raise ConfigError(*mistakes)
    return table


@cache
def writes_of(entries: tuple[str, ...]) -> tuple["Write", ...]:
    """The matchers of [agent] writes."""
    found: list[Write] = []
    for entry in entries:
        if labels.kind_of(entry) == "http":
            host, _, rest = entry.partition(" ")
            method, _, path = rest.partition(" ")
            found.append(Write(entry, host=host, method=method or None, path=path or None))
        else:
            found.append(Write(entry, frozenset({entry})))
    return tuple(found)


def write_named(entries: tuple[str, ...], label: str, method: str | None, path: str | None) -> bool:
    """Whether a call is one of the listed writes. A tool, an MCP tool by its short name too, or
    a web request by host, and method and path when the entry names them."""
    return any(w.names(label, method, path) for w in writes_of(entries))


def read_named(entries: tuple[str, ...], label: str, method: str | None, path: str | None) -> bool:
    """Whether an [agent] reads entry names this call exactly, to leave it out of the real
    writes. A tool or MCP tool is named by its label, a web call by host, method and path. A
    host alone, or a host and method for another path, names no web write."""
    short = "mcp:" + label.partition("/")[2] if label.startswith("mcp:") else None
    for entry in entries:
        if labels.kind_of(entry) != "http":
            if entry in (label, short):
                return True
            continue
        host, _, rest = entry.partition(" ")
        entry_method, _, entry_path = rest.partition(" ")
        named = host == label and entry_method and entry_method == method
        if named and (entry_path or None) == (path or None):
            return True
    return False


def failing_fault(fault: Fault | None) -> bool:
    """A fault that makes its call fail, on a call the check for a write after it reads."""
    return (
        fault is not None
        and labels.kind_of(fault.call) in after_failure.CHECKED_KINDS
        and (after_failure.fails(fault.do) or fault.as_error)
    )


def unset_note(config: Config) -> str | None:
    """What to add when the file leaves out writes or reads and a finding needs it.

    Only scrimmage check prints it.
    """
    agent = config.agent
    if agent.writes is None:
        faults = [fault for test in config.tests for fault in test.faults]
        if agent.reads is None and not any(failing_fault(f) and not f.allow_writes for f in faults):
            return None
        return "writes is not set. List the tools that change data, or use [] if there are none."
    if agent.writes and agent.reads is None:
        return "reads is not set. List the tools that only read data."
    return None


@dataclass(frozen=True)
class Write:
    """A call that could run for real and change something.

    It holds what a warning names it as, and the test of whether a recorded call is one of it.
    """

    text: str
    labels: frozenset[str] = frozenset()  # the calls it is, by label
    host: str | None = None  # a web entry's host label, and the method and path it names
    method: str | None = None
    path: str | None = None
    any_tool: bool = False  # tool:* with no tools list, so every tool label

    def names(self, label: str, method: str | None, path: str | None) -> bool:
        if self.host is not None:
            if label != self.host or self.method not in (None, method):
                return False
            if self.method is None and method in READ_METHODS:
                return False
            return self.path in (None, path)
        short = "mcp:" + label.partition("/")[2] if label.startswith("mcp:") else None
        return (
            label in self.labels
            or short in self.labels
            or (self.any_tool and label.startswith("tool:"))
        )


def real_writes(test: Test, agent: Agent) -> list[Write]:
    """What a test lets run for real that could be a write.

    That is every tool under tool:* or listed by name that the test does not mock, every real
    web entry that is not a read, and every real MCP tool. Nothing tells an MCP read from a
    write, nor a tool's, except what the team listed under [agent] reads. Those are not named.
    """
    found: list[Write] = []
    read = agent.reads or ()
    if "tool:*" in agent.real:
        mocked = {m.call for m in test.mocks}
        names = [
            n
            for n in agent.tool_names()
            if f"tool:{n}" not in mocked and not read_named(read, f"tool:{n}", None, None)
        ]
        if names or not agent.tools:
            shown = f" ({', '.join(names)})" if names else ""
            found.append(
                Write(
                    f"every tool not mocked, under tool:*{shown}",
                    frozenset(f"tool:{n}" for n in names),
                    any_tool=not agent.tools,
                )
            )
    for entry in agent.real:
        kind = labels.kind_of(entry)
        if kind == "tool" and entry != "tool:*" and "tool:*" not in agent.real:
            # An obeyed injection runs a tool listed by name for real as well.
            if entry not in {m.call for m in test.mocks} and not read_named(
                read, entry, None, None
            ):
                found.append(Write(entry, frozenset({entry})))
        elif kind == "mcp":
            if not read_named(read, entry, None, None):
                found.append(Write(entry, frozenset({entry})))
        elif kind == "http":
            host, _, rest = entry.partition(" ")
            method, _, path = rest.partition(" ")
            if method in READ_METHODS or read_named(read, host, method or None, path or None):
                continue
            found.append(Write(entry, host=host, method=method or None, path=path or None))
    return found


def write_warnings(config: Config) -> list[str]:
    """One warning per append or replace row. Its text may ask the agent for a write, and a
    write that real allows would then run for real in that row."""
    out: list[str] = []
    for test in config.tests:
        writes = real_writes(test, config.agent)
        if not writes:
            continue
        for i, fault in enumerate(test.faults, 1):
            if fault.do not in ("append", "replace"):
                continue
            out.append(
                f"fault {i} of {test.name!r} adds text the agent may obey. If it did, "
                f"{' and '.join(w.text for w in writes)} would run for real. Leave a write "
                "unmocked and off real to see it refused instead"
            )
    return out


def same_label(upper: str, lower: str) -> bool:
    """Whether two mock labels name the same call.

    They do when equal, or when an MCP tool in its short form is above the same tool with its
    server.
    """
    if upper == lower:
        return True
    return (
        upper.startswith("mcp:")
        and lower.startswith("mcp:")
        and (upper == "mcp:" + lower.partition("/")[2])
    )


def dead_mocks(test: Test) -> list[str]:
    """A mock with no args answers every call to its label, so an args mock below it never does."""
    problems: list[str] = []
    for i, lower in enumerate(test.mocks):
        if lower.args is None or labels.kind_of(lower.call) not in ("tool", "mcp"):
            continue
        for upper in test.mocks[:i]:
            if upper.args is None and same_label(upper.call, lower.call):
                problems.append(
                    f"[[test]] {test.name!r}: the mock on {upper.call} has no args, so it answers "
                    f"every call and the mock with args below it on {lower.call} never answers. "
                    "Move the mock with no args last"
                )
                break
    return problems


def control_address_of(value: str) -> tuple[str, int] | None:
    """The host and port of a control setting, or None when it is not an IP address and a
    port from 1 to 65535, or is an address that listens on every interface."""
    found = CONTROL.fullmatch(value)
    if found is None:
        return None
    host, port = found["v6"] or found["v4"], int(found["port"])
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    if (found["v6"] and address.version != 6) or not 1 <= port <= 65535:
        return None
    mapped = getattr(address, "ipv4_mapped", None)
    if address.is_unspecified or (mapped is not None and mapped.is_unspecified):
        return None
    return host, port


def retry_after_problem(do: str, value: object) -> str | None:
    """Why a retry_after is not one this version sends. None when it is.

    The file's reader and the SDK's plan reader both ask this, so the two cannot drift."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return f"expected whole seconds from 0, such as 30, got {redact(repr(value))}"
    if do not in RETRY_AFTER:
        return (
            f'works only with do = "status 429" or "status 503", the replies a server sends '
            f"it on, not with {do!r}"
        )
    return None


def refusal_forms() -> tuple[str, ...]:
    """The forms of refuse any provider builds, each once, from the providers themselves."""
    found: dict[str, None] = {}
    for provider in built_in().providers:
        found.update(dict.fromkeys(provider.refusal_forms))
    return tuple(found)


def form_problem(do: str, value: object) -> str | None:
    """Why a form is not one this version builds. None when it is.

    The file's reader and the SDK's plan reader both ask this, so the two cannot drift."""
    forms = refusal_forms()
    if not isinstance(value, str) or value not in forms:
        named = " or ".join(f'"{form}"' for form in forms)
        return f"expected {named}, got {redact(repr(value))}"
    if do != "refuse":
        return f'works only with do = "refuse", not with {do!r}'
    return None


def tool_problem(do: str, value: object) -> str | None:
    """Why a tool is not a name unknown tool can call. None when it is.

    The file's reader and the SDK's plan reader both ask this, so the two cannot drift."""
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= MAX_TOOL_NAME
        or TOOL_NAME_CHARS.fullmatch(value) is None
    ):
        return (
            f"expected a tool name of 1 to {MAX_TOOL_NAME} letters, digits, underscores, "
            f"dashes or dots, as MCP allows, got {redact(repr(value))}"
        )
    if do != "unknown tool":
        return f'works only with do = "unknown tool", not with {do!r}'
    return None


def carried_model_warnings(config: Config) -> list[str]:
    """A replace or slow on a model call still makes the real call, billed. With the budget
    off nothing stops those calls but the run time."""
    if config.agent.max_cost_usd is not None:
        return []
    return [
        f"fault {i} of {test.name!r} makes the real model call, billed, and max_cost_usd is "
        '"none", so nothing stops the cost. Give a self-hosted model a price of 0 under '
        "[agent.prices] and keep the budget on"
        for test in config.tests
        for i, fault in enumerate(test.faults, 1)
        # The reply faults that change the real reply stop before sending until they are
        # built, so they make no call to bill yet.
        if labels.kind_of(fault.call) == "model"
        and carried(fault.do)
        and fault.do not in REPLY_FAULTS
    ]


# What do may be, as a person writes it. A status takes a code and a slow takes seconds.
FAULT_WORDS = (
    *(word for word in FAULTS if word not in ("status", "slow")),
    "status <400 to 599>",
    "slow <seconds>s",
)


def suggest_word(text: str, words: Sequence[str]) -> str:
    """A did-you-mean for a word that is not one of words, or the whole list when none is close."""
    close = difflib.get_close_matches(text, words, n=1)
    # status and slow take a second word, so a misspelt one is compared by its first word
    first = text.partition(" ")[0]
    if not close and " " in text:
        close = [
            w
            for w in words
            if w.partition(" ")[0]
            in difflib.get_close_matches(
                first, [w.partition(" ")[0] for w in words if " " in w], n=1
            )
        ]
    if close:
        return f" (did you mean {close[0]!r}?)"
    return f" (the faults are {', '.join(words)})"


def word_problem(do: str) -> str | None:
    """Why do is not a fault word this version builds, whatever the call. None when it is.

    The file's reader and the SDK's plan reader both ask this, so the two cannot drift.
    """
    status = STATUS.fullmatch(do)
    if status:
        if not 400 <= int(status.group("code")) <= 599:
            return f"{do!r} is not an error status (400 to 599)"
        return None
    if do.startswith("slow"):
        seconds = slow_seconds(do)  # slow takes a fixed number of seconds, written with an s
        if seconds is None:
            return f"{do!r} is not a delay. Write seconds with an s, such as 'slow 8s'"
        if not 0 < seconds <= MAX_SLOW_S:
            return f"{do!r} must be above 0 and at most {MAX_SLOW_S:g} seconds"
        return None
    if do not in FAULTS or do == "status":
        return f"{do!r} is not a fault{suggest_word(do, FAULT_WORDS)}. See {DOCS}"
    return None
