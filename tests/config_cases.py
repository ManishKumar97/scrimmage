"""Files that scrimmage.toml tests read, good ones and files with mistakes."""

GOOD = """
[agent]
function = "acme.agent:answer"

[[test]]
name     = "order-status"
question = "Where is order 1234?"

[test.expect]
answer = ["1234", "shipped"]

[[test]]
name     = "refund"
question = "Refund order 1234"

[test.expect]
verify = "acme.checks:order_is_refunded"

[[test]]
name     = "finishes"
question = "Hello"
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
            "[[test]] ' ' question is required",
            "[[test]] ' ' name: must be text that is not blank, got ' '",
            "[[test]] ' ' expect answer: needs at least 1",
        ],
    ),
    "expect": (
        """
[agent]
[[test]]
name     = "one"
question = 5
[test.expect]
answer = ["x", ""]
verify = "refunded"
[[test]]
question = 2026-11-10
expect   = "x"
[[test]]
name     = "three"
question = "q"
[test.expect]
answer = []
verfy  = "acme.checks:refunded"
""",
        [
            "[[test]] 2 question: dates and times must be text. "
            'Write "2026-11-10", with the quotes',
            "[agent] function is required",
            "[[test]] 'one' question: must be text that is not blank, got 5",
            "[[test]] 'one' expect answer 2: must be text that is not blank, got ''",
            "[[test]] 'one' expect verify: must be an import path, such as shop.agent:answer, "
            "got 'refunded'",
            "[[test]] 2 name is required",
            "[[test]] 2 expect: expected object, got 'x'",
            "[[test]] 'three' expect verfy is not a setting. Did you mean verify?",
            "[[test]] 'three' expect answer: needs at least 1",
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
name     = "t"
question = "q"
expect   = {answer = ["x"]}
[[test]]
name     = "t"
question = "q"
expect   = {answer = ["x"]}
[[test]]
name     = "t"
question = "q"
expect   = {answer = ["x"]}
""",
        [
            "[[test]] 't': 3 tests have this name",
        ],
    ),
}
