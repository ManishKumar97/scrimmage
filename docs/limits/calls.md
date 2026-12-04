# Limits: tools, MCP and web requests

Limits of the tools Scrimmage gates, of MCP tools, and of web requests and recorded mocks.

## Tools and frameworks

- **Tools, web requests and model calls.** Scrimmage gates the tools you list under `tools`, the LangChain tools and the Agents SDK's function tools it finds by itself, requests sent with httpx, httpx2, requests, urllib3, urllib.request or http.client, and model calls.
  See [Safety](../safety.md).

- **asyncio only for async agents.** An async model call outside asyncio, such as under trio, is refused and ends its run, because Scrimmage cannot budget it.
  Synchronous agents are not affected.

- **Two frameworks.** LangChain tools, which LangGraph runs, and the OpenAI Agents SDK's function tools have an adapter.
  A tool on another framework is not gated, so offering it to the model stops the test.

- **Agents SDK handoffs take no fault.** A handoff with no `on_handoff` callback runs no code of yours, so it is recorded as `handoff:<name>` and never refused, and a mock or a fault that names one is a mistake.
  One with an `on_handoff` callback runs your code, so it is refused unless `[agent] real` lists it.
  A fault on an agent switch has no documented origin yet.

- **The Agents SDK's websocket Responses transport is not gated.** It is off by default, and a model call over it does not pass the model gate, so it is neither budgeted nor faulted.
  Tool calls are still gated.
  Use the default HTTP transport in a test.

- **Streamed Agents SDK runs.** A run made with `Runner.run_streamed` is not tested.
  A streamed model reply cannot take `replace` or `append`; see the limit on streaming replies on the [limits page](../limits.md).

- **On Anthropic, a handoff name vouches by name alone.** The check that a request's tool is the handoff compares the tool's description and schema, and an Anthropic request does not carry them in a form Scrimmage compares.
  So on an Anthropic model a tool of the same name as a handoff, which no gate sees, is not caught by the model gate.

- **A tool made to look like a handoff.** A `FunctionTool` built with `object.__new__` that copies a handoff's name, description and schema is vouched for by that handoff.
  That takes code written to get around the gate; see [Safety](../safety.md#what-the-gates-assume).

- **An MCP session swapped after the call is decided.** The Agents SDK adapter reads an MCP server's session when it decides the call, and the SDK reads it again later, so a session your own code swaps between the two is not seen.

- **A tool's function called directly.** `my_tool.func(...)` or `my_tool.coroutine(...)` skips the gate, so nothing refuses or records it.

- **Tool names with no `tools` list.** They are checked after one baseline run, not before it, so a typo costs that one run.
  A tool the agent makes only in some runs may be reported as unknown.

- **An `_arun` that starts `_run` on the default executor itself** counts as two calls and two record lines.
  LangChain's own `_arun` counts as one.

- **A tool changed after the last check.** Classes are checked when they are made, tools when they are made or copied and when they run through LangChain, and all of them before each model request.
  So a class whose `invoke` or `run` is assigned after that, between the model's reply and the call or with no model request at all, runs unchecked.
  A `_run` set on a tool in that gap is still refused.

- **Code written to get around the gate.** None of these is caught: `object.__setattr__` on a copy, a false `__module__` on a class, `BaseTool.invoke = f` patching the library itself, a `__getattribute__` that shows the check a fake `_run`, and a gated tool offered for its schema while a custom node calls a plain function.
  See [Safety](../safety.md#what-the-gates-assume).

- **A tool made with `model_construct`.** Its class is checked, but its name is not known, so offering it to the model stops the test.

- **One unsafe tool blocks its whole name.** A second, gated tool of the same name stops the test too, even if only that one is offered.

- **A plumbing type imported under another name.** If `RunnableConfig as HiddenCfg` is imported only under `TYPE_CHECKING`, a `config: HiddenCfg` argument on a direct `_run` call is recorded, because the written name does not say what it is.

- **A tool with no readable source on Python 3.14.** A function made in the REPL or by `exec`, or kept as a `.pyc` only, has no source to read, so a `config` argument beside an annotation that cannot be resolved is recorded.

- **A wrapper whose `__wrapped__` was set by hand to another function.** On Python 3.14, beside an annotation that cannot be resolved, Scrimmage reads the names of the function `__wrapped__` points to, so a `config` argument can be recorded.

- **LangChain versions.** Tested with langchain-core 1.8 to 1.9.
  A newer one gets a notice; an older one gets none.

- **Agents SDK versions.** Tested with openai-agents 0.20 to 0.26.
  A newer minor version gets a notice; an older one gets none.

- **A library that changes its tool functions** stops the program.
  Faults are not dropped with refusals kept, because the error type is part of what the gate relies on.
  The same goes for `mcp`: a mock must never become a real call.

- **Tools reached by import path.** The gate replaces a listed tool's module attribute once its module has run.
  A list, tuple, set or dictionary your code filled while it loaded, such as a decorator's registry `REGISTRY["refund_order"] = fn` or `TOOLS = [refund_order]`, still holds the original function.
  Scrimmage looks for those as the module loads, in your agent's own modules, as a global or one container down, such as a dictionary of dictionaries.
  Your agent's own modules are those under the tool module's top-level package, and any other module whose file is outside the standard library and the installed packages.
  A decorator's registry is found whether the decorator returns the function, a `functools.wraps` wrapper, or a wrapper written without it that holds the function in its closure.
  When it finds one, the test stops as a mistake before the agent runs, whether the tool is mocked, refused or under `real` with a fault, and the message names the place, such as `acme.registry.REGISTRY['refund_order']`.
  It stops even if nothing calls through the container, such as a list of tools kept only to build a schema, or a command table; keep names there, not functions.
  The fix is to call the tool through its module when the agent calls it, such as `tools.refund_order(...)` or `getattr(tools, name)(...)`, and keep names in the registry, not functions.
  For a method, look it up on the instance or the class at the call.
  The scan does not find these, which keep the original function: a closure, an object's or a class's attribute, a default argument, a `functools.partial`, a dictionary key, a container two or more levels down, a mapping or sequence that is not one of those types or a subclass of one, such as `types.MappingProxyType`, `collections.UserDict` or `collections.UserList`, and a container in an installed package that is not the tool module's own, such as a library's registry.
  Each of them holds the function only if it was made while the tools module loaded; one made later, from the module attribute, holds the gate.
  A framework that keeps the function on its own tool object, as LangChain, the Agents SDK and MCP servers do, is not reported, because its adapter gates the call.
  A second check, in the run, catches most of the rest after the fact: see the next entry.

- **A listed tool the model asked for, found after the call.** When a real model reply asks for a listed tool, and a later model request carries that tool call back with its answer, while no call to the tool reached the gate in between, the whole test stops as a mistake that names the tool; see [Safety](../safety.md#a-tool-the-gate-cannot-reach).
  It finds a tool held on an object, in a `functools.partial` or anywhere else, but the call it finds has already run: a mocked or refused tool ran for real in each run that reached it before the stop, once with `parallel = 1` and in at most N runs with `parallel = N` (4 by default for a function or script agent), and once for each call when a reply calls it several times.
  A reply whose tool call the agent never answers, such as when it asks the model again without it, is not a finding.
  Each call a reply asks for needs its own call at the gate, so a reply that asks for a tool twice needs two.
  A gate call answers the oldest open ask for that tool in the run, so when two conversations ask for the same tool at once, a gated call in one can answer the other's ask; the count stays exact, so a call past the gate is still found, but the stop can come when the other conversation answers.
  It does not look at a streamed reply, a reply Scrimmage built or changed, such as a mock or a reply fault, a tool run in another process than the one that sent the model request, or a call whose answer never goes back to the model.
  So a listed tool the agent calls with no model reply asking for it, or on its last turn, still runs past the gate unseen.
  It can stop a run where nothing skipped the gate: an agent that answers the call without running the tool, such as one that checks the arguments and sends the model an error.
  To tell the two apart, open the run with `scrimmage show`: the model's reply asks for the tool, and the refused `tool:<name>` line follows with no call to it in between; if your code did not call the function there, it is this case.

- **Methods stored as the class is made.** A class whose metaclass, decorator or class body stores its methods in a table, and calls them from the table, keeps the original functions, so the gate cannot reach them.
  A table at the top of the module, such as `TABLE = {"get": Toolkit.get}`, is found and stops the test, as a registry of functions does; a table inside the class is not found.
  A bound method stored before the module finished loading is not found either.
  A method looked up on the instance or the class at the call, such as `getattr(toolkit, name)`, is gated.

- **An alias at the top of a module.** `fetch = get_order` in a module keeps the original function under `fetch`, so a call through `fetch` is not gated or recorded.
  List the alias too, with `{path, name}`.
  An alias in a class body, `fetch = get`, is gated with its method.

- **Two toolkits with the same method names.** Two classes that both have `get_order` need `{path, name}` to tell them apart, and then the label is the name you gave, not the one the model sees, so a model request offering `get_order` is not matched to either.
  Test each toolkit in its own `scrimmage.toml`.

- **Python only.** The SDK must run inside the agent's own Python program.

## MCP tools

- **mcp 2.x only, tested with 2.3.** A program that imports `mcp` 1.x stops with exit code 3, even if it never calls an MCP tool, because 1.x has no place for the gate.
  Install `mcp` 2.x in the test environment.

- **MCP through the official client or a client built on it, such as FastMCP's.** A client of your own that speaks the protocol by itself is not gated at the MCP gate.
  If it sends its own web requests, its POSTs meet the web gate.
  If it is built on `streamable_http_client` and writes its own JSON-RPC messages, they go out through the transport's marked requests, undecided and unrecorded.
  Over stdio nothing sees them.

- **The old SSE transport for MCP.** Its web requests are not marked, so its first POST is refused by the web gate and the run stops.
  Use streamable HTTP or stdio.

- **MCP tools under another name.** A tool the model sees under a name other than the server's, such as `docs_search`, is reported as a tool no gate sees, and the test stops.

- **A hook that posts to the MCP endpoint.** An event hook on the MCP client that sends to the endpoint itself while a request is being sent passes the web gate unseen.

- **A web `GET` or `HEAD` that changes data runs for real.**
  Scrimmage treats those two methods as reads and does not look at what the service does with them.
  Mock the `GET` to keep it from running.
  See [Safety](../safety.md#what-a-web-request-may-do).

- **Only MCP tool calls are gated.** `resources/read`, `prompts/get` and the rest pass, and cannot be mocked or failed.
  A server can act on any of them.
  `resources/read`, `prompts/get`, `completion/complete` and `resources/subscribe` each leave a `real` line.
  See [Safety](../safety.md#what-an-mcp-tool-may-do).

- **Two MCP servers with one name.** Scrimmage cannot tell them apart, and `mcp:docs/search` names both.
  Two servers that give no name are the same case.

- **An MCP label that reads two ways.** Tool `b/c` on server `a` and tool `c` on server `a/b` share the label `mcp:a/b/c`.
  The test stops once both are known, and there is no way to name either one.

- **`mcp:search` before the second server is known.** The ambiguous-label check runs at each call, so a call made before the second server was listed or called goes by that label.

- **A mock on a closed MCP session still answers.** A mock or a fault sends nothing, so it never finds out that the connection has gone.

- **A server that pages its tool list.** Scrimmage reads only the first page.
  When that page has a next page and lacks the mocked tool, the mock answers even if the tool does not exist, so a misspelled label is not caught.
  See [MCP tools](../mcp.md#mocks).

- **A tool its server answers but does not list.** A server that lists tools by permission but takes calls by name can answer a tool it never lists.
  Such a tool cannot be mocked or recorded, and the test stops with exit code 2.
  List the tool on that server, or run it for real under `real`.
  See [MCP tools](../mcp.md#mocks).

## Web requests and recorded mocks

- **POSTs a library sends by itself.** Everything through httpx, httpx2, requests, urllib3, urllib.request, http.client or aiohttp is gated, so these are refused too until listed: the SDK of another model provider, telemetry exporters, and credential requests such as an OAuth token POST, including one an MCP client sends, even to the MCP server's own host.
  A release that gates requests, urllib3, urllib.request, http.client and aiohttp refuses writes through them that used to run, so a program that sent a POST through requests, urllib.request or aiohttp, such as a tracing exporter or a Slack webhook, must now list it under `real` or `background_real`, or mock it.

- **Clients that are not gated.** The gates sit in the clients of httpx, httpx2, aiohttp and urllib3, which requests uses, and in `http.client`, which urllib.request and slack_sdk use.
  A request sent with a raw socket or pycurl, or handed to a transport object by your own code, is not gated, so nothing refuses or mocks it, and a write there is not stopped.
  A request built by hand on `http.client`, as xmlrpc.client sends one, is reported: the report has one warning line per test with the library, the host and the method, `--json` lists it under `notices`, and `scrimmage show` puts it on the run's timeline as `ungated`.
  A request through a urllib3 pool that belongs to botocore, which is what boto3 uses, is not gated either, and is reported under the name `botocore`.
  Almost every AWS call is a POST, so the method says nothing of read or write there.
  Calls to AWS must be listed as tools.

- **A proxy and a new HTTPS tunnel.** The gate decides the target of a request, not the proxy it goes through.
  For an HTTPS target behind a proxy, urllib3 opens the tunnel, and does the handshake with the target, before it sends anything.
  So a refused or mocked HTTPS request through a proxy can still make the proxy open a CONNECT to the target.
  The request itself is never sent.
  http.client, urllib.request and aiohttp open no tunnel for a request that is refused or mocked, because the request is decided before the connection is opened.
  A pool counts as going through a proxy only when its socket goes to the proxy it names.
  A `ProxyManager` pointed at a server that is not a proxy cannot be told apart from a proxy, so a request through it is decided on the host in its URL.
  The same holds for urllib.request: a `ProxyHandler`, or the `http_proxy` and `https_proxy` environment variables, that name a server which is not a proxy make a request that the test lists for the target go to that server instead.

- **A urllib3 connection with no pool takes no mock.** A program that opens `urllib3.connection.HTTPConnection` itself, as some SDKs do, has its request decided before it is sent: a write the test does not list is refused, and a read runs.
  A mock for it, a fault that is a reply, or a change that rides on the real call (`append`, `replace`, `slow`, `garble`, `truncate`) cannot be given to that connection, so the request is refused with a message that says so, and the run is not judged as if the fault had fired.
  A connection fault is raised as the real one would be.
  The gate sits on `urllib3.connection.HTTPConnection.request`, so a connection class of the program's own whose `request` skips urllib3's is not decided.

- **A connection class that skips http.client's methods is not decided.** The gate sits on `http.client.HTTPConnection.request` and `getresponse`.
  A connection class of the program's own whose `request` or `getresponse` does not call them, or a copy of either made before the gate is installed, is not decided, and a mock or a fault held for it is never given.
  A request such a class sends with `putrequest` is observed, as below.

- **A proxy set by hand on http.client is refused.** urllib.request names its proxy, so a request through it is decided on the target, as long as the proxy it names is a proxy.
  A program that opens an `http.client` connection to a proxy itself, and puts the target's whole URL in the request line, cannot be told from a request that names a host the socket does not reach.
  Such a request is refused as a mistake in the test, with a message that says so, and nothing is sent.
  Send it through urllib.request, requests or httpx, or use `set_tunnel` for an HTTPS target, which names the target and is decided on it.

- **A mocked http.client reply has no socket behind it.** The reply is an `http.client.HTTPResponse` read from bytes, so code that reaches for the socket through `reply.fp` or `conn.sock`, as a WebSocket upgrade does, finds none.
  A real reply to a `GET` upgrade is not changed.

- **Messages on a listed WebSocket are not decided or recorded.** The upgrade is one `GET` call line.
  What is sent and received on the socket after it is the program's own, so nothing refuses, mocks, faults or records a message.

- **A WebSocket upgrade through httpx, requests, urllib3 or http.client is decided as a plain `GET`.** A `GET` runs without being listed, so the upgrade runs, and what is sent on the socket after it is not decided or recorded.
  Only aiohttp's `ws_connect` is refused until listed.

- **A transport that sends the request again during one send writes one line.** A client built on a gated one, such as an httpx transport on aiohttp, that repeats the same request, with any body, while httpx's send lasts, as a retry does, is the one call httpx decided.
  The same request sent after the send ends, or from another task or thread, is decided on its own.

- **Under trio, the tasks of one thread are not told apart.** Scrimmage tells tasks apart by asyncio's current task, which trio has none of, so a request another trio task of the same thread sends, with the same method, host, path and query as the one httpx decided, while that send lasts, is one line.
  A request to anywhere else, or from another thread, is decided.

- **An aiohttp connector or resolver of your own.** The gate decides the host in the request's URL, and the connector decides where the socket goes.
  A `UnixConnector`, or a resolver that sends a name to another address, makes a request that the test lists for the host in the URL go to that socket or address instead.
  A proxy given by `proxy=`, by `default_proxy` or by the environment is not this case: the request is decided on its target.

- **A Host header that names another host.** A request to one host with a `Host` header for another is refused as a mistake in the test, with a message that says so, because what the test decided is not what the server would see.
  Send it to the host it is for.

- **A mocked aiohttp reply has no connection behind it.** The reply is an aiohttp reply started from bytes, so `reply.connection` is not a socket, and a WebSocket upgrade through `ws_connect` cannot be mocked.
  Only the aiohttp gate tells an upgrade from a plain request: one that no `real` entry lists is refused, a mock for it is refused with a message that says it cannot answer one, and a listed one runs for real.
  Through httpx on an aiohttp transport a listed upgrade is two `GET` lines, aiohttp's with its 101 and httpx's with its 200.
  A real reply to a `GET` upgrade is not changed.

- **AWS calls through aiobotocore.** The JSON and query-protocol calls are POSTs, so each is refused until listed under `real` or mocked, and the method says nothing of read or write there.
  The REST reads, a `GET` or a `HEAD`, run.
  The instance-metadata token request is a `PUT`, so it is refused too.
  aiobotocore can also send through httpx, which is gated as any httpx client is.
  No test of aiobotocore has run.

- **An aiohttp refused fault names the host, not the address it resolved to.** The message of the injected `ConnectionRefusedError` says `Connect call failed ('shop.example.test', 80)` where a real one names the IP address aiohttp tried.

- **A request built by hand is not decided.** A request built with `putrequest`, `putheader` and `endheaders` on a urllib3 or `http.client` connection is observed, not decided.
  Scrimmage prints a warning that names the host and the method, and a write sent this way is not stopped.
  xmlrpc.client sends this way.
  Send it with `request`, or through requests or httpx, to have it decided.

- **A request outside a run is not reported.** A call through requests, urllib3, urllib.request, http.client or aiohttp made while no run is open, such as at import, is not reported, as with httpx.

- **A copy of the pool's method made before the gate is installed keeps the old one.** A class that copies `HTTPConnectionPool._make_request` into its own body before the program starts, and so before Scrimmage patches urllib3, sends through the copy and is not gated.

- **SOCKS proxies and urllib3's HTTP/2 connection are untested.** Both send through the same pool method as a plain connection, so the gate should decide them the same way.
  No test of either has run, because PySocks and h2 are not installed where the gate is tested.
  Treat a write through either as not stopped until a test shows it is.

- **Model calls through requests, urllib3, urllib.request, http.client or aiohttp.** Only the provider's SDK and httpx are budgeted, so a model call through one of them to a host listed under `model_hosts`, or to a built-in model host, is refused as a mistake in the test's setup, with exit code 2.
  Send it through the provider's SDK or httpx.
  A model path on a host that is not listed keeps the notice it has for httpx, and the web rule.

- **Older libraries stop the program.** The urllib3 gate needs urllib3 2.0 or later, which has the pool method it replaces.
  An older urllib3 stops the program with a message, rather than let its writes through.
  The http.client gate needs the standard library's `request` and `getresponse`, which every Python from 3.11 to 3.14 has; a Python without them stops the program the same way.
  The aiohttp gate needs the client middlewares that aiohttp 3.12 added, so an older aiohttp stops the program with the same message, when a request is sent through it.
  Importing it does nothing.

  The report never shows the path, the query, the headers or the body, and it never changes a row's result or the exit code.
  A request is reported when it is sent, even if the connection then fails.
  A request sent when no run is open, or by a thread after its run closed, goes to stderr and to `scrimmage check --service`, not to a test's report.
  A gated call that finishes after its run's record has closed is not in the record either: it goes to stderr, once for each run and call, and to the service's startup report, which keeps one entry for each distinct notice.
  A raw socket, pycurl or grpc is not reported.
  Only the `tools` list guards such a write: a listed tool that is neither mocked nor under `real` never runs.
  The web gates stop accidental writes, not code written to get around them.
  See [Safety](../safety.md#what-the-gates-assume).

- **A form the model never sent while recording still misses.** `scrimmage record --runs N` makes a miss rarer, not impossible: at N = 5 a form sent in a quarter of the runs is never seen about a quarter of the time.
  See [Recording more than one run](../recording.md#recording-more-than-one-run).

- **One web mock answers any query, at any N.** Several runs with the same method and path and equal replies give one mock that answers every query and every body.

- **The cross-run web rule leaves out `outside_tool` and `credential` calls.** A request made outside a tool in one run does not block the same request saved inside a tool in another.

- **A reply that changes with time is not written at N above 1.** `--runs 5` can write fewer mocks than `--runs 1` for a tool whose reply holds the time.
  Record it with `--runs 1`, write its mock by hand, or leave it under `real`.

- **Mocks with `args` match arguments exactly.** A model that sends `2.0` for `2`, adds an optional argument, or sends a list in another order misses the mock.
  No looser form exists: no subset, no ignored key, no pattern.
  The miss is reported with the arguments sent and the nearest mock, as a warning when the tool is under `real` by name; otherwise the call is refused, as before.
  The evidence is cleaned by a heuristic, and a secret that fits no pattern under an ordinary key name may print.
  A mock with no `args` answers every call to its tool; see [Mocks that miss](../reference/config/mock.md#mocks-that-miss).

- **Request bodies that are not in memory.** A web request sent from a generator or as a multipart upload is decided as usual, but its body is recorded as 0 bytes.

- **A library that loses what mocks are built from.** The test stops with exit code 3 and names the library.
  Until it stops, a mocked read runs for real and a mocked write is refused, which errs on the safe side.

- **`scrimmage record` runs one baseline.** A call a later run would make is not seen; a recorded tool mock answers only the arguments it saw, so a new argument is a miss; see the exact-match entry above.

- **A web mock cannot match a query or a body.** Two GETs that differ only by query, or POSTs with different bodies, get `differs` and are listed by hand when their replies differ.

- **A value that changes between runs is frozen by its mock.** That is what a mock is for.
  A value that changes within one run is listed `nondeterministic`.

## Tested versions

Each gate says which minor versions of its library it was tested with.
A library newer than the last version in its row gets a notice at startup; an older one gets none.
CI also runs the gate tests every day against the newest release of each library, so a break shows within a day of the release.

| Library | Tested from | Tested up to |
|---|---|---|
| aiohttp | 3.12 | 3.14 |
| httpx | 0.28 | 0.29 |
| httpx2 | 2.16 | 2.18 |
| langchain-core | 1.8 | 1.9 |
| mcp | 2.3 | 2.3 |
| openai-agents | 0.20 | 0.26 |
| requests | 2.32 | 2.34 |
| urllib3 | 2.0 | 2.8 |

The OpenAI and Anthropic clients, `langchain-openai` and `langgraph` have no range of their own: their calls pass through the gates above.
