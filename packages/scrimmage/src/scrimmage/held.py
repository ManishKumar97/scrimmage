"""Where the agent's own modules still hold a listed tool's function after its gate was set.

The tools gate replaces a module attribute once the module has run. A container filled
while it ran, such as a decorator's registry or a list of tools, keeps the function itself,
and a call made through it never meets the gate.

The search walks the globals of the agent's own loaded modules: those under the tool
module's top-level package, and any other whose file is outside the standard library and
the installed packages. A global that is a plain container, dict, list, tuple, set or
frozenset or a subclass of one, is read, and so is each plain container inside it, one level
down. A place is reported only when an item is the function itself, by identity.

So nothing is reported that is not a call waiting to skip the gate:

- an object, a class, a closure, a default argument and a framework's tool object are not
  plain containers and are never read, so LangChain's, the Agents SDK's and an MCP server's
  own tool objects never count;
- a dict's keys are not read: a cache keyed by the function looks it up and never calls it;
- a module's own namespace is not a container here: an alias or a re-export is a module
  attribute, which is its own documented limit;
- a library's module is never read, so its caches and registries never count, and the
  standard library's never do.

It reads only containers, never an object's attributes, and runs no code of the team's: the
base types' own methods read each container.
"""

import os
import site
import sys
import sysconfig
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import cache
from types import ModuleType
from typing import Any, cast

PLAIN = (dict, list, tuple, set, frozenset)

# The base types' own methods, so a subclass's code never runs while a container is read.
DICT_ITEMS = cast(Callable[[Any], Iterable[tuple[object, object]]], dict[object, object].items)
DICT_VALUES = cast(Callable[[Any], Iterable[object]], dict[object, object].values)
LIST_COPY = cast(Callable[[Any], list[object]], list[object].copy)
TUPLE_ITER = cast(Callable[[Any], Iterator[object]], tuple[object, ...].__iter__)
SET_COPY = cast(Callable[[Any], set[object]], set[object].copy)
FROZENSET_COPY = cast(Callable[[Any], frozenset[object]], frozenset[object].copy)


@dataclass(frozen=True)
class Held:
    """One place that holds a function."""

    function: object
    where: str  # such as acme.registry.REGISTRY['refund_order']
    name: str  # the global's name


def plain(value: object) -> bool:
    return issubclass(type(value), PLAIN)


def entries(container: object) -> Iterator[tuple[str, object]]:
    """Each item of a plain container, with how to name its place. A dict's keys are not
    items: a cache keyed by the function looks it up and never calls it."""
    kind = type(container)
    if issubclass(kind, dict):
        for key, value in list(DICT_ITEMS(container)):
            yield f"[{shown(key)}]", value
    elif issubclass(kind, list | tuple):
        items = LIST_COPY(container) if issubclass(kind, list) else list(TUPLE_ITER(container))
        for index, item in enumerate(items):
            yield f"[{index}]", item
    elif issubclass(kind, set | frozenset):
        members = SET_COPY(container) if issubclass(kind, set) else FROZENSET_COPY(container)
        for item in list(members):
            yield " (as an item)", item


def shown(key: object) -> str:
    """A key as written, for the common key types; any other key by its type, so no code of
    the team's runs."""
    if type(key) in (str, int, float, bool, bytes) or key is None:
        return repr(key)
    return f"<{type(key).__name__}>"


@cache
def library_folders() -> tuple[str, ...]:
    """The folders of the standard library and of installed packages, each as written and
    with its links resolved, so a module's file is compared as a string, with no call to the
    file system for each module."""
    paths = sysconfig.get_paths()
    found = [paths[k] for k in ("stdlib", "platstdlib", "purelib", "platlib") if k in paths]
    found += site.getsitepackages() if hasattr(site, "getsitepackages") else []
    user = site.getusersitepackages() if hasattr(site, "getusersitepackages") else None
    found += [user] if isinstance(user, str) else []
    spellings = {g(f) for f in found for g in (os.path.abspath, os.path.realpath)}
    return tuple(sorted(os.path.join(f, "") for f in spellings))


def namespace_of(module: object) -> dict[str, object] | None:
    """A module's namespace, read with no attribute lookup on the module: a lazy module, made
    by importlib.util.LazyLoader, would run its code on one, and its error would reach the
    agent's import. Anything in sys.modules that is not a module has none here."""
    if not isinstance(module, ModuleType):
        return None
    try:
        namespace: object = object.__getattribute__(module, "__dict__")
    except AttributeError:  # a module type with no namespace, such as cffi's compiled Lib
        return None
    return cast(dict[str, object], namespace) if type(namespace) is dict else None


def agents(module: str, namespace: dict[str, object], packages: set[str]) -> bool:
    """Whether a loaded module is the agent's own: under one of its packages, or from a file
    outside the standard library and the installed packages. Scrimmage is never the agent."""
    top = module.partition(".")[0]
    if top == "scrimmage":
        return False
    if top in packages:
        return True
    file = namespace.get("__file__")
    if not isinstance(file, str):
        return False
    return not file.startswith(library_folders())


def items_of(container: object) -> list[object]:
    """A plain container's items, as entries reads them, with no label: the fast path."""
    kind = type(container)
    if issubclass(kind, dict):
        return list(DICT_VALUES(container))
    if issubclass(kind, list):
        return LIST_COPY(container)
    if issubclass(kind, tuple):
        return list(TUPLE_ITER(container))
    if issubclass(kind, set):
        return list(SET_COPY(container))
    return list(FROZENSET_COPY(container))


def place_of(container: object, item: object) -> str:
    """Where an item sits in a plain container, as entries names it."""
    return next((place for place, found in entries(container) if found is item), "")


def held(functions: Sequence[object], packages: set[str]) -> list[Held]:
    """Each place an agent module holds one of the functions in a plain container, as a
    global or one container down. packages: the top-level packages that are the agent's,
    whatever their files."""
    wanted = {id(f) for f in functions}
    if not wanted:
        return []
    every = [(n, namespace_of(m)) for n, m in list(sys.modules.items())]
    namespaces = {id(space) for _, space in every if space is not None}
    loaded = [(n, s) for n, s in every if s is not None and agents(n, s, packages)]
    found: list[Held] = []
    seen: set[str] = set()

    def keep(container: object, where: str, name: str) -> None:
        """Each place in this container that holds a wanted function."""
        for place, item in entries(container):
            if id(item) in wanted and (at := f"{where}{place}") not in seen:
                seen.add(at)
                found.append(Held(item, at, name))

    # Ids are compared first, in bulk, and a label is built only for a container that holds
    # a wanted function: a module may hold a dict of a million entries.
    for module, namespace in loaded:
        for name, outer in list(namespace.items()):
            if not plain(outer) or id(outer) in namespaces:  # such as __builtins__
                continue
            items = items_of(outer)
            if not wanted.isdisjoint(map(id, items)):
                keep(outer, f"{module}.{name}", name)
            if not any(issubclass(kind, PLAIN) for kind in set(map(type, items))):
                continue
            for item in items:
                inside = plain(item) and id(item) not in namespaces
                if inside and not wanted.isdisjoint(map(id, items_of(item))):
                    keep(item, f"{module}.{name}{place_of(outer, item)}", name)
    return found
