# pyright: standard, reportPrivateUsage=true
"""The adapter for the OpenAI Agents SDK's function tools and handoffs.

`@function_tool` captures the team's function when it decorates it, so a swap of the module
attribute never sees a call. Every run reaches a function tool through the SDK's own invoker,
which runs the tool inside the tool's failure-error function. The gate sits there: an
injected failure reaches the model as a real failure of that tool does, by the SDK's default
text or the team's own function. The team writes no tools list. The SDK never imports the
Agents SDK: the hook patches it when the agent imports it.

A handoff with no callback of the team's runs no team code, so it is seen and recorded and
never refused. One with a callback, or an invoker that is not the SDK's, is decided like a
tool call under the label handoff:<name>: it runs only when [agent] real lists it.
"""

import dataclasses
import functools
import inspect
import json
import sys
import weakref
from collections.abc import Callable
from types import ModuleType
from typing import Any

from scrimmage import hooks, tool_gate
from scrimmage.decide import Call
from scrimmage.errors import (
    ScrimmageMockError,
    ScrimmageRefused,
    ScrimmageStopped,
    ScrimmageTimeLimit,
)
from scrimmage.http_gate import params
from scrimmage.providers.base import definition_key
from scrimmage.state import ProcessState, RunState

LIBRARY = "openai-agents"
TOOL_MODULE = "agents.tool"
HANDOFF_MODULE = "agents.handoffs"
TESTED = ((0, 20), (0, 26))  # the minor versions this release was tested with
INVOKER = "_FailureHandlingFunctionToolInvoker"
FORMAT = "maybe_invoke_function_tool_failure_error_function"  # the SDK's failure handler
# What ends a run and must never be turned into text for the model, as under LangChain.
ENDS_RUN = (ScrimmageTimeLimit, ScrimmageStopped, ScrimmageMockError)
MINE = "__scrimmage_handoff_invoker__"  # on a handoff: the gate set on it, to find a swap
INNER = "__scrimmage_inner_handoff__"  # on a handoff gate: the SDK's own invoker it wraps
SDK_SERVERS = "agents.mcp.server"  # where the SDK defines its servers and their call_tool
SESSION_SERVER = "_MCPServerWithClientSession"  # the base of the SDK's session-backed ones
# The team's function, kept on the SDK's invoker implementation: a mock is typed from it.
WRAPPED = "__agents_function_tool_wrapped_callable__"
RAW = "__scrimmage_raw_invoker__"  # on a gate: the SDK's own implementation it wraps
GATE_NAME = "Agents SDK gate"  # what scrimmage init says gated a tool
MCP = "mcp"  # the value of agents.tool.ToolOriginType for a tool made from an MCP server's tool


def install(process: ProcessState, stop: Callable[[str], None]) -> None:
    hooks.on_import(TOOL_MODULE, lambda module: patch_tools(module, process, stop))
    hooks.on_import(HANDOFF_MODULE, lambda module: patch_handoffs(module, process, stop))


def missing_in_tools(module: ModuleType) -> str | None:
    """The first thing the gate relies on that this module lacks, or None."""
    invoker = getattr(module, INVOKER, None)
    tool = getattr(module, "FunctionTool", None)
    if not isinstance(invoker, type):
        return INVOKER
    if not isinstance(tool, type) or "on_invoke_tool" not in field_names(tool):
        return "FunctionTool.on_invoke_tool"
    init = (params(vars(invoker).get("__init__")) or [])[:3]
    if init != ["self", "invoke_tool_impl", "on_handled_error"]:
        return f"{INVOKER}.__init__(invoke_tool_impl, on_handled_error)"
    call = vars(invoker).get("__call__")
    # The failure handling must still call the attribute the gate stands in for.
    if "_invoke_tool_impl" not in getattr(getattr(call, "__code__", None), "co_names", ()):
        return f"{INVOKER}._invoke_tool_impl"
    if params(vars(tool).get("__post_init__")) != ["self"]:
        return "FunctionTool.__post_init__"
    if not inspect.iscoroutinefunction(getattr(module, FORMAT, None)):
        return FORMAT
    return None


def missing_in_handoffs(module: ModuleType) -> str | None:
    handoff = getattr(module, "Handoff", None)
    if not isinstance(handoff, type):
        return "Handoff"
    if "tool_name" not in field_names(handoff):
        return "Handoff.tool_name"
    if "on_invoke_handoff" not in field_names(handoff):
        return "Handoff.on_invoke_handoff"
    return None


def field_names(cls: type) -> set[str]:
    return {f.name for f in dataclasses.fields(cls)} if dataclasses.is_dataclass(cls) else set()


def version() -> tuple[int, int] | None:
    try:
        # Not at import: the SDK starts without it. A team's stray module of the same name
        # as one this pulls in can raise, and that must not crash the run.
        import importlib.metadata

        parts = importlib.metadata.version(LIBRARY).split(".")
        return int(parts[0]), int(parts[1])
    except Exception:
        return None


def broken(process: ProcessState, stop: Callable[[str], None], missing: str) -> None:
    (oldest, newest) = TESTED
    message = (
        f"{LIBRARY} {found_version()} does not have {missing}, which Scrimmage gates (it was "
        f"tested with {oldest[0]}.{oldest[1]} to {newest[0]}.{newest[1]}), so its tools cannot "
        "be checked, and the program is stopped"
    )
    process.structure(LIBRARY, message, stop)


def found_version() -> str:
    found = version()
    return "?" if found is None else f"{found[0]}.{found[1]}"


def patch_tools(
    module: ModuleType, owner: ProcessState | RunState, stop: Callable[[str], None]
) -> None:
    """owner: the process, or a run's own process; the adapter keeps no run."""
    process = owner.process if isinstance(owner, RunState) else owner
    if (missing := missing_in_tools(module)) is not None:
        broken(process, stop, missing)
        return
    process.newer_version(LIBRARY, version(), TESTED)
    invoker = getattr(module, INVOKER)
    tool_class = module.FunctionTool
    if getattr(invoker, RAW, False):
        return
    made = invoker.__init__
    created = tool_class.__post_init__
    formatter = getattr(module, FORMAT)
    # By id: a dataclass with eq has no hash, so a WeakSet cannot hold one.
    tools: weakref.WeakValueDictionary[int, Any] = weakref.WeakValueDictionary()

    @functools.wraps(made)
    def gated_init(self: Any, invoke_tool_impl: Any, *args: Any, **kwargs: Any) -> None:
        # The SDK rebinds an invoker to a copied tool with the same implementation: gate its
        # own, so each gate reads the tool of its own invoker.
        raw = getattr(invoke_tool_impl, RAW, invoke_tool_impl)
        made(self, gate_impl(raw, lambda: self._function_tool), *args, **kwargs)

    @functools.wraps(created)
    def tracked_post_init(self: Any) -> None:
        created(self)
        with process.lock:
            tools[id(self)] = self
        vet(self)

    def vet(tool: Any) -> str | None:
        """Record whether a call to this tool reaches the gate. Says why not, if it does not."""
        reason = skips_gate(tool, invoker)
        if reason is None:
            # A tool the MCP gate decides is named by it, from a real tools/list reply: a
            # server of the team's own never goes through that gate, so this one decides it.
            if not handed_to_mcp(tool):
                process.adapted.add(tool.name)  # offered to the model, it will reach the gate
                process.gates[tool.name] = GATE_NAME
        else:
            process.blocked[tool.name] = reason
        return reason

    def recheck() -> None:
        with process.lock:
            live = list(tools.values())
        for tool in live:
            vet(tool)

    async def failure_text(**kwargs: Any) -> Any:
        error = kwargs.get("error")
        if isinstance(error, ENDS_RUN):
            raise error  # not for the model to read: the run is over
        return await formatter(**kwargs)

    process.rechecks.append(recheck)
    module.__dict__[FORMAT] = functools.wraps(formatter)(failure_text)
    setattr(invoker, RAW, True)
    invoker.__init__ = gated_init
    tool_class.__post_init__ = tracked_post_init


def skips_gate(tool: Any, invoker: type) -> str | None:
    """Why a call to this tool could run without passing the gate, if one could."""
    own = tool.on_invoke_tool
    if not isinstance(own, invoker):
        return (
            f"{tool.name} cannot be gated, because its on_invoke_tool is the team's own "
            "function and not the Agents SDK's"
        )
    if type(own).__call__ is not invoker.__call__:
        return f"{tool.name} cannot be gated, because its invoker replaces the SDK's __call__"
    if not tool_gate.is_gate(getattr(own, "_invoke_tool_impl", None)):
        return f"{tool.name} cannot be gated, because its _invoke_tool_impl was replaced"
    return None


def parsed(text: object) -> dict[str, object]:
    """The call's arguments: the SDK passes the model's JSON text. Text that is no JSON object
    is kept as it came, under a name no mock's args can name."""
    try:
        value = json.loads(text) if isinstance(text, str) and text else {}
    except ValueError:
        return {"<unparsed arguments>": str(text)}
    return value if isinstance(value, dict) else {"<unparsed arguments>": str(text)}


def from_mcp(tool: Any) -> bool:
    """A tool made from an MCP server's tool: the MCP gate decides its call."""
    if getattr(tool, "_mcp_tool_binding", None) is not None:
        return True
    origin = getattr(tool, "_tool_origin", None)
    return str(getattr(getattr(origin, "type", None), "value", "")) == MCP


def mcp_server(tool: Any) -> object | None:
    """The MCP server an MCP-derived tool calls: the SDK's implementation closes over it."""
    impl = getattr(getattr(tool, "on_invoke_tool", None), "_invoke_tool_impl", None)
    raw = getattr(impl, RAW, impl)
    # Before 0.22 the SDK built it as partial(MCPUtil.invoke_mcp_tool, server, tool, ...).
    if isinstance(raw, functools.partial):
        named = getattr(raw.func, "__name__", "") == "invoke_mcp_tool"
        return raw.args[0] if named and raw.args else None
    names = getattr(getattr(raw, "__code__", None), "co_freevars", ())
    cells = getattr(raw, "__closure__", None) or ()
    for name, cell in zip(names, cells, strict=False):
        if name == "server":
            try:
                return cell.cell_contents
            except ValueError:
                return None
    return None


def client_session(session: object) -> bool:
    """Whether this is an mcp.ClientSession whose calls reach send_request, where the MCP gate
    sits: the library's own class, with neither call_tool nor send_request replaced on its
    type or set on the instance. A wrapper of the team's, or a subclass that overrides either,
    is not."""
    module = sys.modules.get("mcp.client.session")
    library = getattr(module, "ClientSession", None)
    if not isinstance(library, type) or not isinstance(session, library):
        return False
    own = vars(session)
    return all(
        name not in own and getattr(type(session), name, None) is getattr(library, name, None)
        for name in ("call_tool", "send_request")
    )


def session_backed(server: object) -> bool:
    """Whether the server's calls go through an mcp.ClientSession, where the MCP gate sits:
    its call_tool is the SDK's own, on a subclass of _MCPServerWithClientSession and not replaced,
    and the session it holds now is the library's, with nothing wrapped around it. The session
    is read when the call is decided, as connect() sets it and a team can replace it."""
    call = getattr(type(server), "call_tool", None)
    # The SDK's own call_tool on any of its session-backed servers: the stdio and SSE ones use
    # the base's, and the Streamable HTTP one adds retries round the same session. A call_tool
    # of the team's is defined in the team's module and is not this.
    if getattr(call, "__module__", "") != SDK_SERVERS:
        return False
    # Every class down to the session-backed base is the SDK's own. A team's subclass can
    # replace a private step of the call, such as _run_with_retries, so it is left to this gate.
    mro = type(server).__mro__
    base = next(
        (
            i
            for i, c in enumerate(mro)
            if c.__name__ == SESSION_SERVER and c.__module__ == SDK_SERVERS
        ),
        None,
    )
    if base is None or any(c.__module__ != SDK_SERVERS for c in mro[: base + 1]):
        return False
    # A callable set on the instance in place of a class attribute, such as call_tool or any
    # private step of the call, can run I/O of the team's that never reaches the MCP gate.
    if any(callable(value) and hasattr(type(server), name) for name, value in vars(server).items()):
        return False
    return client_session(getattr(server, "session", None))


def handed_to_mcp(tool: Any) -> bool:
    """A tool whose call the MCP gate decides. Any doubt, such as no server found or a server
    of the team's own, leaves the call to this gate, which is the safe side."""
    if not from_mcp(tool):
        return False
    server = mcp_server(tool)
    return server is not None and session_backed(server)


def awaiting(impl: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(impl)
    async def awaited(*args: Any, **kwargs: Any) -> Any:
        return await impl(*args, **kwargs)

    return awaited


NO_ERROR = (
    "is an OpenAI Agents SDK function tool; its output has no error flag, in the SDK or on "
    'the wire. Remove as_error, or use do = "error", which the SDK turns into its own error text'
)


def gate_impl(impl: Callable[..., Any], own: Callable[[], Any]) -> Callable[..., Any]:
    """A gate in place of the invoker's implementation, so it runs inside the failure handling.

    own: the FunctionTool this invoker belongs to, once the SDK has bound it.
    """
    function = getattr(impl, WRAPPED, None) or impl
    original = impl
    if not inspect.iscoroutinefunction(impl):  # a callable object the SDK awaits all the same
        impl = awaiting(impl)

    def describe(args: tuple[Any, ...], kwargs: dict[str, Any]) -> tool_gate.Gated | None:
        context, text = args[0], args[1]
        tool = own()
        if tool is not None and handed_to_mcp(tool):
            return None  # the MCP gate sees the call of the server's tool, which is this one
        name = tool.name if tool is not None else getattr(context, "tool_name", None)
        if not isinstance(name, str) or not name:
            raise ScrimmageRefused("an Agents SDK tool was called with no name, so it is refused")
        fix = ""
        if tool is not None and from_mcp(tool):  # the MCP gate does not decide this call
            fix = (
                f" This tool comes from an MCP server Scrimmage does not gate, so mcp: labels "
                f'do not apply to it; use "tool:{name}" instead.'
            )
        return tool_gate.Gated(
            name, parsed(text), function, RuntimeError, fix=fix, no_error=NO_ERROR
        )

    gated = tool_gate.gate_with(impl, describe)
    setattr(gated, RAW, original)
    return gated


def patch_handoffs(
    module: ModuleType, owner: ProcessState | RunState, stop: Callable[[str], None]
) -> None:
    process = owner.process if isinstance(owner, RunState) else owner
    if (missing := missing_in_handoffs(module)) is not None:
        broken(process, stop, missing)
        return
    handoff = module.Handoff
    made = handoff.__init__
    if getattr(made, RAW, False):
        return

    # By id, as for tools: a dataclass with eq has no hash.
    made_here: weakref.WeakValueDictionary[int, Any] = weakref.WeakValueDictionary()

    @functools.wraps(made)
    def seen_init(self: Any, *args: Any, **kwargs: Any) -> None:
        made(self, *args, **kwargs)
        # A handoff is a function tool to the model: its name is one a gate sees, kept apart
        # from the tools, so it never vouches for a tool of the same name. It vouches only for
        # a tool the request describes as this handoff does.
        key = definition_key(
            getattr(self, "tool_description", None), getattr(self, "input_json_schema", None)
        )
        with process.lock:
            process.handoffs.setdefault(self.tool_name, set()).add(key)
            process.handoff_gate = GATE_NAME
            if runs_team_code(getattr(self.on_invoke_handoff, INNER, self.on_invoke_handoff)):
                process.team_handoffs.add(self.tool_name)
            made_here[id(self)] = self
        mine = recorded(self.on_invoke_handoff, process, self)
        setattr(self, MINE, mine)
        self.on_invoke_handoff = mine

    def recheck() -> None:
        """A handoff whose invoker was replaced after it was made runs outside the gate."""
        with process.lock:
            live = list(made_here.values())
        for item in live:
            name = item.tool_name
            reason = (
                f"{name} cannot be gated, because the on_invoke_handoff of its handoff is not "
                "the one Scrimmage set"
            )
            if item.on_invoke_handoff is not getattr(item, MINE, None):
                process.blocked[name] = reason
            elif process.blocked.get(name) == reason:
                del process.blocked[name]  # put back as it was

    process.rechecks.append(recheck)
    setattr(seen_init, RAW, True)
    handoff.__init__ = seen_init


def runs_team_code(invoke: Callable[..., Any]) -> bool:
    """Whether a handoff's invoker could run code of the team's. The SDK's own, made by
    handoff() with no on_handoff callback, runs none; any other shape is taken to."""
    if not isinstance(invoke, functools.partial) or len(invoke.args) != 1:
        return True
    redacting, impl = invoke.func, invoke.args[0]
    if getattr(redacting, "__name__", "") != "_invoke_handoff_with_redaction":
        return True
    if getattr(impl, "__name__", "") != "_invoke_handoff_impl":
        return True
    names = getattr(getattr(impl, "__code__", None), "co_freevars", ())
    cells = getattr(impl, "__closure__", None) or ()
    for name, cell in zip(names, cells, strict=False):
        if name == "on_handoff":
            try:
                return cell.cell_contents is not None
            except ValueError:
                return True
    return True


CALLBACK = (
    "; a handoff with a callback runs the team's code, so it cannot be mocked: list it "
    "under [agent] real if the callback is safe"
)


def recorded(invoke: Callable[..., Any], process: ProcessState, handoff: Any) -> Callable[..., Any]:
    """The handoff's invoker, leaving a line for each switch. A plain handoff is not decided,
    and a refusal would break every agent that has one. One that runs the team's code is
    decided like a tool call, as handoff:<name>, and runs only when [agent] real lists it."""
    invoke = getattr(invoke, INNER, invoke)  # a clone of a handoff is made again from the first
    team = runs_team_code(invoke)

    @functools.wraps(invoke)
    async def switch(*args: Any, **kwargs: Any) -> Any:
        run = process.current()
        if run is None:  # code outside any run, or a plain request to a service
            return await invoke(*args, **kwargs)
        name = handoff.tool_name
        call = Call("tool", f"handoff:{name}", name)
        if team:
            step = run.decide(run.with_args(call, {}), {})
            if step.decision.action != "real":
                run.fail(step, run.refusal(step, CALLBACK))
        else:
            step = run.passed(call)
        try:
            result = await invoke(*args, **kwargs)
        except BaseException as exc:
            run.finish(step, error=exc)
            raise
        run.finish(step)
        return result

    setattr(switch, RAW, True)
    setattr(switch, INNER, invoke)
    return switch
