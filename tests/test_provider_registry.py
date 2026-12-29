"""Tests of how Scrimmage tells which model provider a request is for, and what it asks of it.

The second half checks our own code layout. Only the providers package may know the paths and
reply keys of an API. Every other module asks the registry.
"""

import ast
import functools
import json
import re
import tomllib
from pathlib import Path

import pytest

import scrimmage
from scrimmage import labels
from scrimmage.config import ModelHost
from scrimmage.plan import Plan
from scrimmage.providers.registry import ProviderRegistry, built_in, builtin_providers, registry_for
from test_provider_contract import CASES

SRC = Path(scrimmage.__file__).parent
ROOT = Path(__file__).parents[1]
PROVIDER_NAMES = [provider.name for provider in builtin_providers()]
PLAN = Plan(run="r", test="t", row="row", mocks=(), faults=(), tools=(), real=(), time_limit_s=1.0)

MODEL_CALLS = [
    ("/v1/chat/completions", "openai", "chat"),
    ("/v1/chat/completions/", "openai", "chat"),
    ("/v1/chat/completions?api-version=1", "openai", "chat"),
    ("/openai/v1/responses", "openai", "chat"),
    ("/v1/embeddings", "openai", "embeddings"),
    ("/v1/moderations", "openai", "moderations"),
    ("/v1/responses/input_tokens", "openai", "input_tokens"),
    ("/v1/messages", "anthropic", "chat"),
    ("/v1/messages/", "anthropic", "chat"),
    ("/anthropic/v1/messages?beta=true", "anthropic", "chat"),
    ("/v1/messages/count_tokens", "anthropic", "input_tokens"),
]
OTHER_REQUESTS = [
    ("GET", "/v1/chat/completions"),
    ("GET", "/v1/messages"),
    ("POST", "/v1/models"),
    ("POST", "/v1/messages/batches"),
    ("POST", "/v1/threads/t_1/messages"),  # OpenAI's Assistants API, which is not supported
]


def names_of(registry: ProviderRegistry, host: str) -> list[str]:
    return [provider.name for provider in registry.candidates(host)]


@pytest.mark.parametrize("order", [("openai", "anthropic"), ("anthropic", "openai")])
def test_the_path_picks_the_provider_on_a_host_that_serves_both(order: tuple[str, str]) -> None:
    """A gateway such as LiteLLM serves both APIs on one host."""
    registry = registry_for(tuple(("gw.test", name) for name in order))
    for path, name, op in MODEL_CALLS:
        found = registry.resolve("gw.test", path, "POST")
        assert found == (registry.get(name), op), path
    for method, path in OTHER_REQUESTS:
        assert registry.resolve("gw.test", path, method) is None, path


def test_a_providers_own_host_serves_only_that_provider() -> None:
    registry = built_in()
    hosts = {"openai": "api.openai.com", "anthropic": "api.anthropic.com"}
    for name, host in hosts.items():
        assert names_of(registry, host) == [name]
        for path, owner, op in MODEL_CALLS:
            expected = (registry.get(name), op) if owner == name else None
            assert registry.resolve(host, path, "POST") == expected, path


def test_a_model_call_to_an_unknown_host_is_found_by_its_path() -> None:
    registry = built_in()
    assert registry.candidates("example.com") == ()
    assert registry.resolve("example.com", "/v1/chat/completions", "POST") is None
    for path, name, op in MODEL_CALLS:
        assert registry.probe(path, "POST") == (registry.get(name), op), path
    for method, path in OTHER_REQUESTS:
        assert registry.probe(path, method) is None, path


def test_the_providers_of_a_host_are_the_configured_ones_first_and_each_once() -> None:
    listed = (("gw.test", "openai"), ("gw.test", "openai"), ("api.openai.com", "anthropic"))
    registry = registry_for(listed)
    assert names_of(registry, "gw.test") == ["openai"]
    assert names_of(registry, "api.openai.com") == ["anthropic", "openai"]


def test_an_unknown_provider_is_refused() -> None:
    with pytest.raises(ValueError, match=r"'gw\.test' names the unknown provider 'nope'"):
        registry_for((("gw.test", "nope"),))
    with pytest.raises(ValueError, match="unknown provider 'nope'"):
        built_in().get("nope")
    plan = PLAN.to_json()
    plan["model_hosts"] = [{"host": "gw.test", "provider": "nope"}]
    with pytest.raises(ValueError, match="unknown provider 'nope'"):
        Plan.from_json(plan)


def test_a_plan_builds_the_registry_of_its_model_hosts_once() -> None:
    plan = Plan.from_json({**PLAN.to_json(), "model_hosts": [{"host": "gw", "provider": "openai"}]})
    assert plan.model_hosts == (ModelHost("gw", "openai"),)
    assert names_of(plan.registry, "gw") == ["openai"]
    assert plan.registry is registry_for((("gw", "openai"),))
    assert plan.registry is not built_in()
    assert "registry" in vars(plan)  # kept on the plan, so a request does no lookup


def test_the_labels_and_both_schemas_know_every_provider() -> None:
    assert list(labels.PROVIDERS) == PROVIDER_NAMES
    plan = json.loads((SRC / "schemas" / "plan.v1.json").read_text())
    config = json.loads((SRC / "schemas" / "scrimmage-toml.v1.json").read_text())
    for schema, settings in ((plan, plan), (config, config["$defs"]["agent"])):
        host = settings["properties"]["model_hosts"]["items"]["properties"]
        assert host["provider"]["enum"] == PROVIDER_NAMES

        pattern = schema["$defs"]["model_label"]["pattern"]
        for name in PROVIDER_NAMES:
            for label in (f"model:{name}", f"model:{name}/embeddings"):
                assert labels.check_model(label, "test") == label
                assert re.search(pattern, label), label
        assert re.search(pattern, "model")
        assert re.search(pattern, "model:*/embeddings")
        assert not re.search(pattern, "model:*/nonesuch")
        words = set(re.findall(r"[a-z_]+", pattern))
        assert words == {"model", *labels.MODEL_OPS, *PROVIDER_NAMES}


# From here on, the tests read our own source code.

REGISTRY_NAMES = {"ProviderRegistry", "registry_for", "built_in"}
MAY_NAME_A_PROVIDER = {"labels.py", "init.py"}
# These patterns start with a slash and are not a provider's path.
ALLOWED_PATTERNS = {
    ("control.py", r"/v1/plans/([A-Za-z0-9_-]{1,64})"),
    ("credentials.py", r"/{2,}"),
    ("labels.py", r"/(?:(?![?#])[\x21-\x7e])*"),
}
# LangGraph keeps its messages under this key.
ALLOWED_WORDS = {("langchain_gate.py", "messages")}
# These modules get a model's reply from its provider, so they never parse JSON themselves.
NO_JSON_PARSING = {"http_gate.py", "state.py", "show.py"}
# These functions of show.py read Scrimmage's own records.
RECORD_READERS = {"summary_of", "timeline"}
JSON_LIBRARIES = {"json", "orjson", "ujson", "simplejson"}
# Python calls that look inside any object, which the type checker does not stop.
INSPECTORS = {"isinstance", "getattr", "hasattr", "vars", "repr", "str", "ascii", "format", "cast"}
# These read the content of any object, or import names that this check cannot follow.
FORBIDDEN_IMPORTS = {
    "gc.*",
    "gc.get_referents",
    "gc.get_referrers",
    "gc.get_objects",
    "inspect.*",
    "inspect.getmembers",
    "re.*",
    "regex.*",
}
PICKLE_HOOKS = {"__reduce__", "__reduce_ex__", "__getstate__"}


def product_modules() -> list[Path]:
    """Every module that is not part of a provider."""
    return [
        path
        for path in sorted(SRC.rglob("*.py"))
        if path.parent.name not in ("providers", "impl") and not path.name.startswith("provider_")
    ]


def names_defined_in(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names |= {target.id for target in targets if isinstance(target, ast.Name)}
    return names


@functools.cache
def provider_only_names() -> set[str]:
    """The names that only the providers package may use."""
    names: set[str] = set()
    for path in (SRC / "providers" / "impl").glob("*_changes.py"):
        names |= {name for name in names_defined_in(path) if not name.startswith("_")}
    for path in product_modules():
        names -= names_defined_in(path)
    names |= {type(provider).__name__ for provider in builtin_providers()}
    return names | {path.stem for path in SRC.glob("provider_*.py")} | PICKLE_HOOKS


@functools.cache
def api_paths() -> set[str]:
    """The last one and two parts of each chat path, with and without a leading slash."""
    paths: set[str] = set()
    for case in CASES.values():
        for _, path, op in case.ops:
            if op == "chat":
                parts = path.split("?")[0].strip("/").split("/")
                for tail in (parts[-1], "/".join(parts[-2:])):
                    paths |= {tail, f"/{tail}"}
    return paths


def imports_in(tree: ast.AST) -> list[tuple[str, str]]:
    """Each imported name with its full name, such as r and re for import re as r."""
    found: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(alias.asname or alias.name, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            found += [(a.asname or a.name, f"{module}.{a.name}") for a in node.names]
    return found


def full_name(node: ast.AST, imports: dict[str, str]) -> str:
    if isinstance(node, ast.Name):
        return imports.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return f"{full_name(node.value, imports)}.{node.attr}"
    return ""


def names_used(tree: ast.AST) -> set[str]:
    """The full name of everything the code imports or refers to."""
    imports = dict(imports_in(tree))
    used = {full_name(node, imports) for node in ast.walk(tree)}
    return (used | {full for _, full in imports_in(tree)}) - {""}


def forbidden_name(name: str) -> bool:
    parts = name.split(".")
    if name.startswith("scrimmage.providers.registry."):
        return parts[3] not in REGISTRY_NAMES
    if name.startswith("scrimmage.providers."):
        return parts[2] not in ("base", "registry")
    return name in FORBIDDEN_IMPORTS or not provider_only_names().isdisjoint(parts)


def parses_json(name: str) -> bool:
    library = name.split(".")[0]
    is_json = library in JSON_LIBRARIES and name not in ("json", "json.dumps")
    return is_json or name.endswith(".raw_decode")


def text_of(node: ast.AST, constants: dict[str, str]) -> str:
    """The text of a string, of a constant that holds one, or of strings joined together."""
    if isinstance(node, ast.Constant):
        return str(node.value)
    if isinstance(node, ast.Name):
        return constants.get(node.id, "")
    if isinstance(node, ast.BinOp):
        return text_of(node.left, constants) + text_of(node.right, constants)
    if isinstance(node, ast.JoinedStr):
        return "".join(text_of(value, constants) for value in node.values)
    return ""


def paths_matched(tree: ast.AST) -> list[str]:
    """The text of each regex, each startswith or endswith, and each match case."""
    imports = dict(imports_in(tree))
    constants: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and (text := text_of(node.value, constants)):
                    constants[target.id] = text

    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = full_name(node.func, imports)
            if name.startswith(("re.", "regex.")) or name.endswith((".startswith", ".endswith")):
                patterns = [word.value for word in node.keywords if word.arg == "pattern"]
                found += [text_of(value, constants) for value in [*node.args[:1], *patterns]]
        elif isinstance(node, ast.match_case):
            found += [text_of(leaf, {}) for leaf in ast.walk(node.pattern)]
    return found


def inspected_wire_values(tree: ast.AST) -> list[str]:
    """The variables that hold a parsed request or reply and are looked into."""
    types = [
        name
        for name, full in imports_in(tree)
        if full in ("scrimmage.providers.base.Fields", "scrimmage.providers.base.Reply")
    ]
    if not types:
        return []
    wire_type = re.compile(rf"\b({'|'.join(types)})\b")

    held: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.arg) and node.annotation:
            if wire_type.search(ast.unparse(node.annotation)):
                held.add(node.arg)
        elif isinstance(node, ast.AnnAssign) and wire_type.search(ast.unparse(node.annotation)):
            held.add(ast.unparse(node.target))
        elif isinstance(node, ast.Assign):
            value = ast.unparse(node.value)
            if any(word in value for word in ("request_fields(", "parse_reply(", "NO_FIELDS")):
                held |= {ast.unparse(target) for target in node.targets}

    looked_into: list[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and ast.unparse(node.func) in INSPECTORS:
            looked_into += node.args[:2]
        elif isinstance(node, ast.FormattedValue):
            looked_into.append(node.value)
        elif isinstance(node, ast.AnnAssign) and ast.unparse(node.annotation) == "Any":
            looked_into += [node.value] if node.value else []
    return [ast.unparse(value) for value in looked_into if ast.unparse(value) in held]


def problems_in(source: str, module: str = "") -> list[str]:
    """What this source knows about a provider that only the provider should know."""
    tree = ast.parse(source)
    names = names_used(tree)
    docstrings = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    strings = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and (module, node.value) not in ALLOWED_WORDS
    ]
    wire_keys = {key for case in CASES.values() for key in case.wire_keys}

    found = [f"uses {name}" for name in names if forbidden_name(name)]
    found += [f"relative import {name}" for _, name in imports_in(tree) if name[0] == "."]
    found += [f"names the API path {text}" for text in strings if text in api_paths()]
    found += [f"names the reply key {text}" for text in strings if text in wire_keys]
    if module not in MAY_NAME_A_PROVIDER:
        found += [f"names the provider {text}" for text in strings if text in PROVIDER_NAMES]
    for text in strings:
        if "scrimmage.provider_" in text or "providers.impl" in text or text in PICKLE_HOOKS:
            found.append(f"names {text}")
    if "_wire_value" in source:
        found.append("names _wire_value")
    for text in paths_matched(tree):
        is_path = text.startswith("/") or any(path in text for path in api_paths())
        if is_path and (module, text) not in ALLOWED_PATTERNS:
            found.append(f"matches the path {text}")
    found += [f"looks into {name}" for name in inspected_wire_values(tree)]

    if module in NO_JSON_PARSING:
        if module == "show.py":
            tree.body = [n for n in tree.body if getattr(n, "name", "") not in RECORD_READERS]
        found += [f"parses JSON with {name}" for name in names_used(tree) if parses_json(name)]
    return found


def test_only_the_providers_package_knows_a_providers_api() -> None:
    problems = {
        str(path.relative_to(SRC)): problems_in(path.read_text(), path.name)
        for path in product_modules()
    }
    assert {module: found for module, found in problems.items() if found} == {}


@pytest.mark.parametrize(
    ("code", "problem"),
    [
        # Reaching a provider's own code.
        ("from scrimmage import provider_openai", "uses scrimmage.provider_openai"),
        ("import scrimmage.provider_openai", "uses scrimmage.provider_openai"),
        ("from scrimmage.providers.impl import wire", "uses scrimmage.providers.impl.wire"),
        ("from scrimmage.providers.new import New", "uses scrimmage.providers.new.New"),
        (
            "from scrimmage.providers.registry import PROVIDERS",
            "uses scrimmage.providers.registry.PROVIDERS",
        ),
        (
            "from scrimmage.provider_openai import usage\nfrom scrimmage.state import usage",
            "uses scrimmage.provider_openai.usage",
        ),
        ("from .state import Run", "relative import .state.Run"),
        ("x.provider_openai.usage", "uses x.provider_openai"),
        ("OpenAI()", "uses OpenAI"),
        ("from scrimmage.changes import chat_kind", "uses scrimmage.changes.chat_kind"),
        ("changes.model_change('garble', 'chat')", "uses changes.model_change"),
        ("CHAT_CHANGES['garble']", "uses CHAT_CHANGES"),
        ("load('scrimmage.provider_' + name)", "names scrimmage.provider_"),
        ("load('scrimmage.providers.impl.openai')", "names scrimmage.providers.impl.openai"),
        # Naming a provider, a path of its API or a key of its replies.
        ("call.provider == 'openai'", "names the provider openai"),
        ("call.provider == 'anthropic'", "names the provider anthropic"),
        ("op == 'responses'", "names the API path responses"),
        ("path == '/chat/completions'", "names the API path /chat/completions"),
        ("path == 'v1/messages'", "names the API path v1/messages"),
        ("reply['choices']", "names the reply key choices"),
        ("reply.get('stop_reason')", "names the reply key stop_reason"),
        # Matching a path by its form.
        ("path.endswith('/other')", "matches the path /other"),
        ("path.startswith('/x')", "matches the path /x"),
        ("import re\nre.search('/messages$', path)", "matches the path /messages$"),
        ("import re\nre.search('.*/messages$', path)", "matches the path .*/messages$"),
        ("import re\nre.compile(pattern='/other')", "matches the path /other"),
        ("import re\nP = '/other'\nre.search(P, path)", "matches the path /other"),
        ("import re\nre.search('/ot' + 'her', path)", "matches the path /other"),
        ("import re\nre.search(f'/other/{x}', path)", "matches the path /other/"),
        ("import re as r\nr.match('/other', path)", "matches the path /other"),
        ("from re import search as s\ns('/other', path)", "matches the path /other"),
        ("import regex\nregex.search('/other', path)", "matches the path /other"),
        ("from re import *", "uses re.*"),
        ("match path:\n    case 'a' | '/b':\n        pass", "matches the path /b"),
        # Reading the content of a parsed request or reply by a way around its class.
        ("fields._wire_value", "names _wire_value"),
        ("getattr(fields, '_wire_value')", "names _wire_value"),
        ("import inspect\ninspect.getmembers(fields)", "uses inspect.getmembers"),
        ("import gc as g\ng.get_referents(fields)", "uses gc.get_referents"),
        ("from gc import get_objects", "uses gc.get_objects"),
        ("fields.__reduce_ex__(2)", "uses fields.__reduce_ex__"),
        ("getattr(fields, '__getstate__')()", "names __getstate__"),
    ],
)
def test_the_layout_check_finds_each_way_around_the_registry(code: str, problem: str) -> None:
    assert problem in problems_in(code)


@pytest.mark.parametrize(
    "code",
    [
        *(f"def f(fields: Fields):\n    {name}(fields)" for name in sorted(INSPECTORS - {"cast"})),
        "def f(fields: Fields):\n    cast(Any, fields)",
        "def f(fields: 'Fields | None'):\n    f'{fields}'",
        "def f(fields: Reply):\n    held: Any = fields",
        "fields: Fields = make()\nstr(fields)",
        "fields = provider.request_fields(body)\nstr(fields)",
        "fields = provider.parse_reply(body)\nstr(fields)",
    ],
)
def test_the_layout_check_finds_code_that_looks_into_a_parsed_request_or_reply(code: str) -> None:
    code = f"from scrimmage.providers.base import Fields, Reply\n{code}"
    assert problems_in(code) == ["looks into fields"]


@pytest.mark.parametrize("module", sorted(NO_JSON_PARSING))
def test_the_layout_check_finds_json_parsing_where_it_is_not_allowed(module: str) -> None:
    for code, problem in (
        ("import json\njson.loads(body)", "parses JSON with json.loads"),
        ("import json as j\nj.load(file)", "parses JSON with json.load"),
        ("from json import loads", "parses JSON with json.loads"),
        ("import json\njson.JSONDecoder().decode(body)", "parses JSON with json.JSONDecoder"),
        ("import json.decoder", "parses JSON with json.decoder"),
        ("decoder.raw_decode(body)", "parses JSON with decoder.raw_decode"),
        ("import orjson", "parses JSON with orjson"),
        ("import ujson", "parses JSON with ujson"),
        ("import simplejson", "parses JSON with simplejson"),
    ):
        assert problem in problems_in(code, module), code
        assert problems_in(code, "cli.py") == [], code


ALLOWED_CODE = '''
"""A docstring may name scrimmage.provider_openai, openai and responses."""
import gc
import inspect
import json
import re
from scrimmage import changes, state
from scrimmage.providers.base import Fields, ModelProvider
from scrimmage.providers.registry import ProviderRegistry, built_in, registry_for

class Text(str):
    def __reduce__(self):
        return Text, (str(self),)

def use(provider: ModelProvider, fields: Fields, record, path):
    provider.model_name(fields)
    provider.name
    isinstance(record, dict) and getattr(record, "get")
    record.get("stream"), record.get("model"), "embeddings", "input_tokens"
    changes.change_text(record, 1)
    path.endswith(".py")
    path.replace("openai-key", "k").split("/")
    re.compile(r"\\d+/\\d+"), re.sub("a/b", "", path)
    inspect.signature(use)
    gc.collect()
    json.dumps(record).encode()
    match path:
        case "chat" | "x/y":
            pass
'''


def test_the_layout_check_allows_ordinary_code() -> None:
    assert problems_in(ALLOWED_CODE, "http_gate.py") == []


def test_the_exceptions_of_the_layout_check_hold_for_their_own_module_only() -> None:
    names = "LIBRARIES = ('openai', 'anthropic')"
    assert problems_in(names, "labels.py") == []
    assert problems_in(names, "init.py") == []
    assert len(problems_in(names, "http_gate.py")) == 2

    pattern = "import re\nre.compile('/{2,}')"
    assert problems_in(pattern, "credentials.py") == []
    assert problems_in(pattern, "http_gate.py") == ["matches the path /{2,}"]
    assert problems_in(pattern.replace("2", "3"), "credentials.py") == ["matches the path /{3,}"]


def test_the_import_contract_lists_every_provider_module() -> None:
    """The lint-imports command reads this contract from pyproject.toml."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    contracts = {c["name"]: c for c in config["tool"]["importlinter"]["contracts"]}
    contract = contracts["Only the providers package reaches a model provider"]
    provider_modules = {f"scrimmage.{path.stem}" for path in SRC.glob("provider_*.py")}
    allowed = {"scrimmage.providers.registry -> scrimmage.providers.impl"}
    for module in provider_modules:
        allowed |= {
            f"scrimmage.providers.** -> {module}",
            f"{module} -> scrimmage.providers.impl.wire",
            f"{module} -> scrimmage.providers.impl.marks",
        }
    assert contract["source_modules"] == ["scrimmage.*"]
    assert set(contract["forbidden_modules"]) == {"scrimmage.providers.impl", *provider_modules}
    assert set(contract["ignore_imports"]) == allowed
    assert not contract.get("allow_indirect_imports", False)


def test_the_functions_that_open_a_parsed_request_are_not_in_the_shared_interface() -> None:
    interface = (SRC / "providers" / "base.py").read_text()
    for function in ("fields_dict", "wrap_fields", "reply_value"):
        assert function not in interface
