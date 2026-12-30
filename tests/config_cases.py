"""Files that scrimmage.toml tests read, good ones and files with mistakes."""

GOOD = """
[agent]
function = "acme.agent:answer"

[[test]]
name  = "order-status"
input = "Where is order 1234?"

[[test.mock]]
tool    = "acme.tools:get_order"
args    = {order_id = "1234"}
returns = {status = "shipped"}

[[test.mock]]
tool    = "acme.tools:send_email"
returns = {status = "sent"}

[test.expect]
answer = ["1234", "shipped"]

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
answer = ["could not find"]

[[test]]
name  = "refund"
input = {order_id = "1234", reason = "damaged"}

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
expect  = {answer = []}
""",
        [
            "[agent] functon is not a setting. Did you mean function?",
            "[agent] function: must be an import path, such as shop.agent:answer, got 'acme.agent'",
            "[[test]] ' ' name: must be text that is not blank, got ' '",
            "[[test]] ' ' expect answer: needs at least 1",
        ],
    ),
    "expect": (
        """
[agent]
[[test]]
name  = "one"
input = 5
[test.expect]
answer = ["x", ""]
verify = "refunded"
[[test]]
input = 2026-11-10
expect   = "x"
[[test]]
name  = "three"
input = "q"
[test.expect]
answer = []
verfy  = "acme.checks:refunded"
""",
        [
            '[[test]] 2 input: dates and times must be text. Write "2026-11-10", with the quotes',
            "[agent] function is required",
            "[[test]] 'one' input: must be text, or a table of arguments, got 5",
            "[[test]] 'one' expect answer 2: must be text that is not blank, got ''",
            "[[test]] 'one' expect verify: must be an import path, such as shop.agent:answer, "
            "got 'refunded'",
            "[[test]] 2 name is required",
            "[[test]] 2 expect: expected object, got 'x'",
            "[[test]] 'three' expect verfy is not a setting. Did you mean verify?",
            "[[test]] 'three' expect answer: needs at least 1",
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
            "[[test]] 't' expect calls 1 tool is required",
            "[[test]] 't' expect calls 1 args: expected object, got '1234'",
            "[[test]] 't' expect calls 2 arg is not a setting. Did you mean args?",
            "[[test]] 't' expect calls 2 tool: must be an import path, such as shop.agent:answer, "
            "got 'get_order'",
            "[[test]] 't' expect calls 2 times: must be a whole number, 0 or more, got -1",
            "[[test]] 't' expect calls 3 times: must be a whole number, 0 or more, got True",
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
            "[[test]] 't' mock 1 tool: must be an import path, such as shop.agent:answer, "
            "got 'get_order'",
            "[[test]] 't' mock 1 args: expected object, got ['1234']",
            "[[test]] 't' mock 2 return is not a setting. Did you mean returns?",
            "[[test]] 't' mock 2 tool is required",
            "[[test]] 't' mock 2 returns is required",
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
            "[[test]] 't' fault 1 tool: must be an import path, such as shop.agent:answer, "
            "got 'get_order'",
            "[[test]] 't' fault 1 do: must be error or timeout, got 'explode'",
            "[[test]] 't' fault 2 tool is required",
            "[[test]] 't' fault 2 do: must be error or timeout, got 5",
        ],
    ),
    "no tests": (
        """
[agent]
function = "acme.agent:answer"
""",
        [
            "[[test]] is required",
        ],
    ),
    "empty list of tests": (
        """
test = []
[agent]
function = "acme.agent:answer"
""",
        [
            "[[test]]: needs at least 1",
        ],
    ),
    "names": (
        """
[agent]
function = "acme.agent:answer"
[[test]]
name  = "t"
input = "q"
expect   = {answer = ["x"]}
[[test]]
name  = "t"
input = "q"
expect   = {answer = ["x"]}
[[test]]
name  = "t"
input = "q"
expect   = {answer = ["x"]}
""",
        [
            "[[test]] 't': 3 tests have this name",
        ],
    ),
    "clashing faults": (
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
            "[[test]] 't': acme.tools:get_order has a mock and a fault. Keep one",
            "[[test]] 't': acme.tools:send_email has 2 faults. Keep one",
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
            "[[test]] 'the same mock twice' mock 3: never used, because "
            "mock 1 answers the same calls first",
            "[[test]] 'the mock for every call comes first' mock 3: never used, because "
            "mock 1 answers the same calls first",
        ],
    ),
}
