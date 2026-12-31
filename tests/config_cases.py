"""Files that scrimmage.toml tests read, good ones and files with mistakes."""

GOOD = """
[agent]
function = "acme.agent:answer"
timeout_seconds = 60

[environment]
setup = "acme.fixtures:create_tables"

[[test]]
name  = "order-status"
input = "Where is order 1234?"
runs  = 10
min_passes = 8

[[test.mock]]
tool    = "acme.tools:get_order"
args    = {order_id = "1234"}
returns = {status = "shipped"}

[[test.mock]]
tool    = "acme.tools:send_email"
returns = {status = "sent"}

[test.expect]
answer_contains = ["1234", "shipped"]

[[test.expect.calls]]
tool = "acme.tools:get_order"
args = {order_id = "1234"}

[[test.expect.calls]]
tool    = "acme.tools:send_email"
returns = {status = "sent"}
times   = 1

[[test.expect.calls]]
tool  = "acme.tools:cancel_order"
times = 0

[[test]]
name  = "order-status, but the lookup fails"
input = "Where is order 1234?"

[[test.fault]]
tool = "acme.tools:get_order"
do   = "timeout"

[test.expect]
answer_contains = ["could not find"]

[[test]]
name  = "refund"
input = {order_id = "1234", reason = "damaged"}
runs  = 3
setup = "acme.fixtures:one_open_order"

[test.expect]
verify = "acme.checks:order_is_refunded"

[[test]]
name = "finishes"
"""

# Files with mistakes, each with every message that check must give, in order.
BAD = {
    "agent": (
        """
[agent]
function = "acme.agent"
functon  = "acme.agent:answer"
[[test]]
name    = " "
expect  = {answer_contains = []}
""",
        [
            "[agent] functon: unknown, did you mean function?",
            "[agent] function: expected a path such as shop.agent:answer, got 'acme.agent'",
            "[[test]] ' ' name: expected text, got ' '",
            "[[test]] ' ' expect answer_contains: expected 1 or more, got 0",
        ],
    ),
    "expect": (
        """
[agent]
[[test]]
name  = "one"
input = 5
[test.expect]
answer_contains = ["x", ""]
verify = "refunded"
[[test]]
input = 2026-11-10
expect   = "x"
[[test]]
name  = "three"
input = "q"
[test.expect]
answer_contains = []
verfy  = "acme.checks:refunded"
""",
        [
            "[[test]] 2 input: expected text, got 2026-11-10 without quotes",
            "[agent] function: missing",
            "[[test]] 'one' input: expected text or a table, got 5",
            "[[test]] 'one' expect answer_contains 2: expected text, got ''",
            "[[test]] 'one' expect verify: expected a path such as shop.agent:answer, "
            "got 'refunded'",
            "[[test]] 2 name: missing",
            "[[test]] 2 expect: expected object, got 'x'",
            "[[test]] 'three' expect verfy: unknown, did you mean verify?",
            "[[test]] 'three' expect answer_contains: expected 1 or more, got 0",
        ],
    ),
    "calls": (
        """
[agent]
function = "acme.agent:answer"
[[test]]
name  = "t"
input = "q"
[[test.expect.calls]]
args  = "1234"
[[test.expect.calls]]
tool  = "get_order"
times = -1
arg   = {order_id = "1234"}
[[test.expect.calls]]
tool  = "acme.tools:get_order"
times = true
""",
        [
            "[[test]] 't' expect calls 1 tool: missing",
            "[[test]] 't' expect calls 1 args: expected object, got '1234'",
            "[[test]] 't' expect calls 2 arg: unknown, did you mean args?",
            "[[test]] 't' expect calls 2 tool: expected a path such as shop.agent:answer, "
            "got 'get_order'",
            "[[test]] 't' expect calls 2 times: expected 0 or more, got -1",
            "[[test]] 't' expect calls 3 times: expected 0 or more, got True",
        ],
    ),
    "mocks": (
        """
[agent]
function = "acme.agent:answer"
[[test]]
name  = "t"
input = "q"
[[test.mock]]
tool    = "get_order"
args    = ["1234"]
returns = 1
[[test.mock]]
return = "sent"
""",
        [
            "[[test]] 't' mock 1 tool: expected a path such as shop.agent:answer, got 'get_order'",
            "[[test]] 't' mock 1 args: expected object, got ['1234']",
            "[[test]] 't' mock 2 return: unknown, did you mean returns?",
            "[[test]] 't' mock 2 tool: missing",
            "[[test]] 't' mock 2 returns: missing",
        ],
    ),
    "faults": (
        """
[agent]
function = "acme.agent:answer"
[[test]]
name  = "t"
input = "q"
[[test.fault]]
tool = "get_order"
do   = "explode"
[[test.fault]]
do = 5
""",
        [
            "[[test]] 't' fault 1 tool: expected a path such as shop.agent:answer, got 'get_order'",
            "[[test]] 't' fault 1 do: expected error, timeout or timeout_after_execution, "
            "got 'explode'",
            "[[test]] 't' fault 2 tool: missing",
            "[[test]] 't' fault 2 do: expected error, timeout or timeout_after_execution, got 5",
        ],
    ),
    "no tests": (
        """
[agent]
function = "acme.agent:answer"
""",
        [
            "[[test]]: missing",
        ],
    ),
    "empty list of tests": (
        """
test = []
[agent]
function = "acme.agent:answer"
""",
        [
            "[[test]]: expected 1 or more, got 0",
        ],
    ),
    "names": (
        """
[agent]
function = "acme.agent:answer"
[[test]]
name  = "t"
input = "q"
expect   = {answer_contains = ["x"]}
[[test]]
name  = "t"
input = "q"
expect   = {answer_contains = ["x"]}
[[test]]
name  = "t"
input = "q"
expect   = {answer_contains = ["x"]}
""",
        [
            "[[test]] 't': name used 3 times",
        ],
    ),
    "setup": (
        """
[agent]
function = "acme.agent:answer"
[environment]
setup   = "create_tables"
cleanup = "acme.fixtures:drop_tables"
[[test]]
name  = "t"
setup = 5
""",
        [
            "[environment] cleanup: unknown",
            "[environment] setup: expected a path such as shop.agent:answer, got 'create_tables'",
            "[[test]] 't' setup: expected a path such as shop.agent:answer, got 5",
        ],
    ),
    "numbers": (
        """
[agent]
function = "acme.agent:answer"
timeout_seconds = 0
[[test]]
name       = "t"
runs       = 0
min_passes = "all"
""",
        [
            "[agent] timeout_seconds: expected 1 or more, got 0",
            "[[test]] 't' runs: expected 1 or more, got 0",
            "[[test]] 't' min_passes: expected 1 or more, got 'all'",
        ],
    ),
    "unreachable min_passes": (
        """
[agent]
function = "acme.agent:answer"
[[test]]
name       = "five runs"
runs       = 5
min_passes = 6
[[test]]
name       = "one run"
min_passes = 2
""",
        [
            "[[test]] 'five runs' min_passes: expected 5 or less, got 6",
            "[[test]] 'one run' min_passes: expected 1 or less, got 2",
        ],
    ),
    "conflicting faults": (
        """
[agent]
function = "acme.agent:answer"
[[test]]
name  = "t"
[[test.mock]]
tool    = "acme.tools:get_order"
returns = "shipped"
[[test.fault]]
tool = "acme.tools:get_order"
do   = "timeout"
[[test.fault]]
tool = "acme.tools:send_email"
do   = "timeout"
[[test.fault]]
tool = "acme.tools:send_email"
do   = "error"
""",
        [
            "[[test]] 't' acme.tools:get_order: has a mock and a fault",
            "[[test]] 't' acme.tools:send_email: has 2 faults",
        ],
    ),
    "duplicate calls": (
        """
[agent]
function = "acme.agent:answer"
[[test]]
name = "t"
[[test.expect.calls]]
tool = "acme.tools:get_order"
args = {order_id = "1234", limit = 1}
[[test.expect.calls]]
tool = "acme.tools:get_order"
args = {order_id = "9999"}
[[test.expect.calls]]
tool  = "acme.tools:get_order"
args  = {limit = 1, order_id = "1234"}
times = 2
""",
        [
            "[[test]] 't' expect calls 3: repeated, use times",
        ],
    ),
    "unused mocks": (
        """
[agent]
function = "acme.agent:answer"
[[test]]
name = "the same mock twice"
[[test.mock]]
tool    = "acme.tools:get_order"
args    = {order_id = "1234", fields = ["status"]}
returns = "shipped"
[[test.mock]]
tool    = "acme.tools:get_order"
args    = {order_id = "9999"}
returns = "not found"
[[test.mock]]
tool    = "acme.tools:get_order"
args    = {order_id = "1234", fields = ["status"]}
returns = "lost"
[[test]]
name = "the mock for every call comes first"
[[test.mock]]
tool    = "acme.tools:get_order"
returns = "not found"
[[test.mock]]
tool    = "acme.tools:send_email"
returns = "sent"
[[test.mock]]
tool    = "acme.tools:get_order"
args    = {order_id = "1234"}
returns = "shipped"
[[test]]
name = "the mock for every call comes last"
[[test.mock]]
tool    = "acme.tools:get_order"
args    = {order_id = "1234"}
returns = "shipped"
[[test.mock]]
tool    = "acme.tools:get_order"
returns = "not found"
""",
        [
            "[[test]] 'the same mock twice' mock 3: unused, mock 1 matches first",
            "[[test]] 'the mock for every call comes first' mock 3: unused, mock 1 matches first",
        ],
    ),
}
