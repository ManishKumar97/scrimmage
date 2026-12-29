"""Secrets are removed from every text Scrimmage records or prints, and other text is kept."""

import base64
import json
import random
import re
import time
from pathlib import Path
from typing import cast

import pytest

from scrimmage import capture
from scrimmage import redact as redact_module
from scrimmage.redact import redact, redacted, replacements, spans

SECURITY_PAGE = Path(__file__).parents[1] / "docs" / "security.md"
REMOVED = "[secret removed]"
JWT = "eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.c2lnbmF0dXJlMTIz"
BASIC = "Basic dXNlcjpodW50ZXIy"

# One secret for each literal the quick check looks for. A new kind of secret needs its own.
SAMPLES = {
    "sk-": "sk-" + "a" * 20,
    "AKIA": "AKIA" + "A" * 16,
    "ASIA": "ASIA" + "B" * 16,
    "AIza": "AIza" + "c" * 35,
    "ghp_": "ghp_" + "d" * 36,
    "gho_": "gho_" + "d" * 36,
    "ghu_": "ghu_" + "d" * 36,
    "ghs_": "ghs_" + "d" * 36,
    "ghr_": "ghr_" + "d" * 36,
    "github_pat_": "github_pat_" + "e" * 22,
    "xox": "xoxb-" + "1" * 10,
    "xapp-": "xapp-" + "2" * 10,
    "bearer": "bearer " + "f" * 16,
    "authorization": "Authorization: Basic dXNlcjpwYXNz",
    "password=": "password=hunter2",
    "password%3d": "password%3Dhunter2",
    "passwd=": "passwd=hunter2",
    "passwd%3d": "passwd%3dhunter2",
    "token=": "token=hunter2",
    "token%3d": "token%3Dhunter2",
    "secret=": "secret=hunter2",
    "secret%3d": "secret%3Dhunter2",
    "secret_access_key=": "secret_access_key=hunter2",
    "secret_access_key%3d": "SECRET_ACCESS_KEY%3Dhunter2",
    "api_key=": "api_key=hunter2",
    "api_key%3d": "api_key%3Dhunter2",
    "api%5fkey=": "api%5Fkey=hunter2",
    "api%5fkey%3d": "api%5Fkey%3Dhunter2",
    "pgpass=": "PGPASS=hunter2",
    "pgpass%3d": "PGPASS%3Dhunter2",
    "mysql_pwd=": "MYSQL_PWD=hunter2",
    "mysql_pwd%3d": "MYSQL_PWD%3Dhunter2",
    "Illegal header": "Illegal header value b'x '",
}
# More ways to write a secret, each with the part of the text that is removed.
WRITTEN_SECRETS = [
    ("authorization: basic dXNlcjpwYXNz==", "authorization: basic dXNlcjpwYXNz=="),
    ("-H 'Authorization: Basic dXNlcjpwYXNz'", "Authorization: Basic dXNlcjpwYXNz"),
    ('see {"Authorization": "Basic dXNlcjpwYXNz"}', 'Authorization": "Basic dXNlcjpwYXNz'),
    ('see {"Authorization ": "Basic dXNlcjpwYXNz"}', 'Authorization ": "Basic dXNlcjpwYXNz'),
    ("[(b'Authorization', b'Basic dXNlcjpwYXNz')]", "Authorization', b'Basic dXNlcjpwYXNz"),
    ("xoxe.xoxp-" + "1" * 10, "xoxe.xoxp-" + "1" * 10),
    ("Illegal header name b'x'", "Illegal header name b'x'"),
    # Names
    ("PASSWORD=hunter2", "PASSWORD=hunter2"),
    ("access_token=hunter2", "access_token=hunter2"),
    ("client_secret=hunter2", "client_secret=hunter2"),
    ("a_b_c_secret=zz", "a_b_c_secret=zz"),
    ("DB_PASSWORD=hunter2", "DB_PASSWORD=hunter2"),
    ("AWS_SECRET_ACCESS_KEY=abc", "AWS_SECRET_ACCESS_KEY=abc"),
    ("GITHUB_TOKEN=ghp_x", "GITHUB_TOKEN=ghp_x"),
    ("MY_API_KEY=k", "MY_API_KEY=k"),
    ("PGPASSWORD=hunter2", "PGPASSWORD=hunter2"),
    ("NGROK_AUTHTOKEN=hunter2", "NGROK_AUTHTOKEN=hunter2"),
    ("authtoken=hunter2", "authtoken=hunter2"),
    ("accesstoken=hunter2", "accesstoken=hunter2"),
    # Prefixes that are harmless before token only
    ("SYNC_PASSWORD=hunter2", "SYNC_PASSWORD=hunter2"),
    ("DB_SYNC_PASSWORD=hunter2", "DB_SYNC_PASSWORD=hunter2"),
    ("next_secret=hunter2", "next_secret=hunter2"),
    ("cursor_api_key=hunter2", "cursor_api_key=hunter2"),
    ("PAD_SECRET=hunter2", "PAD_SECRET=hunter2"),
    # Where a value ends
    ("passwd=hunter2&x=1", "passwd=hunter2"),
    ("password=hun%20ter%2B2", "password=hun%20ter%2B2"),
    ("grant_type=password&password=p%40ss&u=a", "password=p%40ss"),
    ("password=hunter2, then", "password=hunter2,"),
    ("user=admin, password=changeme, host=db", "password=changeme,"),
    ("password=Summer.Time", "password=Summer.Time"),
    ("a\ntoken=abc", "token=abc"),
    ("DB_HOST=db\\nDB_PASSWORD=hunter2\\n", "DB_PASSWORD=hunter2"),
    ("a\\tpassword=hunter2", "password=hunter2"),
    ("password=hun\\ter2zz", "password=hun\\ter2zz"),
    ("PGPASSWORD=p\\$ss and more", "PGPASSWORD=p\\$ss"),
    ("log password=ab\\u00e4cdef end", "password=ab\\u00e4cdef"),
    ("log password=ab\u00e4cdef end", "password=ab\u00e4cdef"),
    # Quotes and brackets
    ("password='hunter2'", "password='hunter2'"),
    ('password="two words"', 'password="two words"'),
    ("password='a\\b'", "password='a\\b'"),
    ("password='a\"b'", "password='a\"b'"),
    ('password="a\'b"', 'password="a\'b"'),
    ('curl -d "token=abc"', "token=abc"),
    ("export DB_PASSWORD='x'", "DB_PASSWORD='x'"),
    ("password=<hunter2>", "password=<hunter2>"),
    ("password=<unclosed more", "password=<unclosed"),
]


def redact_in_each_form(text: str) -> dict[str, str]:
    """The text redacted as plain text, inside JSON and as a Python value."""
    python_value = cast("dict[str, str]", capture.clean({"log": text})[0])
    return {
        "plain text": redact(text),
        "inside JSON": json.loads(redact(json.dumps({"log": text})))["log"],
        "Python value": python_value["log"],
    }


def redacted_by_every_pass(text: str) -> tuple[str, int]:
    """The result when the quick check that skips clean texts always says yes."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(redact_module, "LITERALS", ("",))  # every text holds the empty string
        return redacted(text)


def mixed_texts() -> list[str]:
    """Secrets, parts of secrets and plain words joined at random."""
    rng = random.Random(20261108)
    pieces = [
        *SAMPLES.values(),
        *SAMPLES,
        JWT,
        "eyJ",
        "://",
        "https://a.b/c?k=SECRET",
        "https://user:pw@host/x",
        "BEARER\t" + "h" * 16,
        "Bearer \u017f" + "i" * 16,
        "token=[secret removed]",
        "xoxe." + SAMPLES["xox"],
        "\ud800",
        "\n",
        "\\n",
        "-",
        "_",
        "task-abc",
        "plain words",
        r"password=abc\"2zz",
        r"password=C:\new2zz",
        r"next_page_token=x\"",
        "next_page_token=x\\n",
        'next_page_token=x"',
        "f(token=tok)\\n",
    ]
    texts: list[str] = []
    for _ in range(2000):
        parts = rng.choices(pieces, k=rng.randint(1, 12))
        if rng.random() < 0.3:  # cut a piece in two, or put something inside it
            i = rng.randrange(len(parts))
            at = rng.randrange(len(parts[i]) + 1)
            parts[i] = parts[i][:at] + rng.choice(["", " ", "x", "-", "://"]) + parts[i][at:]
        texts.append(rng.choice(["", " ", "/"]).join(parts))
    return texts


# Each kind of secret


def test_every_kind_of_secret_is_removed_and_named() -> None:
    literals = {literal for secret in redact_module.SECRETS for literal in secret.literals}
    assert set(SAMPLES) == literals, "each literal needs a sample"
    for secret in redact_module.SECRETS:
        for literal in secret.literals:
            sample = SAMPLES[literal]
            assert redacted(sample) == (REMOVED, 1), sample
            assert spans(sample) == [(0, len(sample), secret.name)]


@pytest.mark.parametrize(("text", "removed"), WRITTEN_SECRETS)
def test_the_old_module_kept_each_new_secret_and_the_new_one_removes_it(
    text: str, removed: str
) -> None:
    expected = text.replace(removed, REMOVED)
    assert redact(text) == expected
    assert redact(expected) == expected
    assert redact("log: " + text) == "log: " + expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        *(
            (before + JWT, before + REMOVED)
            for before in ("token=", "id_token_", "a-", "", "line\\n", "x.", "api.example.com.")
        ),
        ("eyJhbGciOiJIUzI1.eyJzsk-aaaaaaaaaaaaaaaaaaaa.c2lnbmF0dXJlMTIz", REMOVED),
        (f"eyJaaaaaaaaa.bbbbbbbbbb.{JWT}.dGFnZ2dnZ2c.cGFydA", REMOVED),
    ],
)
def test_a_jwt_is_removed_after_any_separator(text: str, expected: str) -> None:
    assert redact(text) == expected


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("for url 'https://a.b/c?api_key=SECRET'", "for url 'https://a.b/c?[removed]'"),
        ('see "http://a.b?x=SECRET" now', 'see "http://a.b?[removed]" now'),
        ("https://a.b/c#SECRET", "https://a.b/c#[removed]"),
        ("https://user:SECRET@a.b/c", "https://[removed]@a.b/c"),
        (
            "postgres://u:SECRET@db:5432/x?sslmode=require",
            "postgres://[removed]@db:5432/x?[removed]",
        ),
        ("https://a.b/c and https://d.e/f?y=SECRET", "https://a.b/c and https://d.e/f?[removed]"),
        ("'https://a.b/x?q=O'Brien&api_key=SECRET'", "'https://a.b/x?[removed]'"),
        ("https://a.b/x?q=back\\slash&k=SECRET end", "https://a.b/x?[removed] end"),
        ("'https://usr:pa'SECRET@a.b/x'", "'https://[removed]@a.b/x'"),
        ("(https://a.b/c?x=SECRET).", "(https://a.b/c?[removed])."),
        ("https://a.b/x?token=sk-" + "a" * 20 + " end", "https://a.b/x?[removed] end"),
        ("'https://a.b/c' and 'https://d.e/f'", "'https://a.b/c' and 'https://d.e/f'"),
        ("no url here? a=1", "no url here? a=1"),
        ("1.https://u:SECRET@c.d/y?k=SECRET", "1.https://[removed]@c.d/y?[removed]"),
        ("-ihttps://c.d/y?k=SECRET", "-ihttps://c.d/y?[removed]"),
        ("'https://a.b/x','https://u:SECRET@c.d/y'", "'https://a.b/x','https://[removed]@c.d/y'"),
        ("https://a.b/f/https://u:SECRET@c.d/y", "https://a.b/f/https://[removed]@c.d/y"),
        ("https://a.b,https://u:SECRET@c.d/y", "https://a.b,https://[removed]@c.d/y"),
    ],
)
def test_a_url_keeps_its_place_but_not_its_query_or_credentials(text: str, kept: str) -> None:
    assert redact(text) == kept
    assert redact(kept) == kept


def test_a_marker_is_removed_with_what_sticks_to_it() -> None:
    assert redact("password=[secret removed]hunter2") == REMOVED
    assert redact("token=[removed]hunter2") == REMOVED
    assert redact("password=[secret removed]") == "password=[secret removed]"
    assert redact("password=[secret removed] x") == "password=[secret removed] x"


# Text that is not a secret


@pytest.mark.parametrize(
    "text",
    [
        # Paging names, counts, flags and tokenizer names
        *(f"{word}_token=abc" for word in ("next", "page", "continuation", "pagination")),
        *(f"{word}_token=abc" for word in ("sync", "cursor")),
        *(f"{word}_token=2" for word in ("eos", "bos", "pad", "unk", "sep", "cls")),
        *(f"{word}_token=1" for word in ("is", "has", "top", "max", "min", "num", "n")),
        *(f"{word}_secret=1" for word in ("is", "has", "top", "max", "min", "num", "n")),
        "DB_IS_SECRET=abc",
        "Next_Page_Token=abc",
        "next_page_token=Q2F/zX+9w==,status=ok",
        "is_secret=1%2Cis_secret=1",
        "is_secret=1,%20next_page_token=a",
        "mytoken=5",
        "next_page_token=atoken=b",
        # Empty values
        "password=",
        "password=&user=a",
        "password= ",
        "secret=\n",
        'password=""',
        "password=''",
        'see {"a": "password=", "b": "x"} here',
        'see {"password=": "x", "n": 1} here',
        'see ["token=", "hello"] here',
        # Code
        "def f(password=None):",
        "f(token=tok)",
        "f(token=tok, n=1)",
        "x = f(a, password=secret_value)",
        "f(password=True) and token=False",
        "x password=True ok",
        # Prose and paths
        "Reset your password at https://example.com/account",
        "the secret is out",
        "a token bucket limits the rate",
        "password: hunter2",
        "https://example.com/api/token/refresh",
        "/v1/auth/token/lookup",
        # Not a Basic credential
        "authorization basic info",
        "basic usage, see Authorization in the docs",
        "Authorization: Basic",
        "Authorization: Basic abc",
        "the basic dXNlcjpwYXNz is prose",
        # Already removed
        "token=[removed]",
        # A long s is not an s, and an encoded letter is not a letter of a name
        "pa\u017f\u017fword=hunter2",
        "%70assword=hunter2",
        # JSON
        '{"note": "send token="}',
        '{"token": "", "max_token": "3", "next_page_token": "abc"}',
        '{"password": "[secret removed]", "author": "x"}',
        '[["authorization", "Bearer"], ["token", null]]',
        '{"Authorization": "Basic realm"}',
    ],
)
def test_prose_empty_values_and_paths_are_kept(text: str) -> None:
    assert redact(text) == text
    assert spans(text) == []


def test_a_json_key_named_password_is_left_to_the_recording_layer() -> None:
    text = '{"password": "hunter2", "token": "abc"}'
    assert redact(text) == text
    assert capture.clean(json.loads(text))[0] == {"password": REMOVED, "token": REMOVED}


@pytest.mark.parametrize(
    "text",
    [
        "Authorization=Basic%20dXNlcjpwYXNzd29yZA==",
        "x=password%253Dhunter22222",
        'Content-Disposition: form-data; name="password"\r\n\r\nhunter22222\r\n',
    ],
    ids=["basic-with-percent-20", "double-encoded-field", "multipart-field"],
)
def test_the_three_shapes_the_security_page_says_are_not_cleaned_are_kept_as_they_are(
    text: str,
) -> None:
    assert redact(text) == text


# Where a name and its value begin and end


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("set it (PASSWORD=hunter2) then", "set it ([secret removed] then"),
        ("(a, PGPASSWORD=hunter2, b)", "(a, [secret removed] b)"),
        ("x = f(a) + (password=changeme)", "x = f(a) + ([secret removed]"),
        ("password=True-Love99", REMOVED),
        ("token=None:abc123", REMOVED),
        ("password=False/xyz", REMOVED),
        (r"password=True\"2zz", REMOVED),
        ("user=admin,password=changeme,host=db", "user=admin,[secret removed]"),
        ("x = (a,password=changeme)", "x = (a,[secret removed]"),
        ("f(token=tok,password=hunter2!)", "f(token=tok,[secret removed]"),
        ("f(token=a.b)", "f([secret removed]"),
    ],
)
def test_only_none_true_false_and_a_bare_argument_of_a_named_call_are_code(
    text: str, expected: str
) -> None:
    assert redact(text) == expected


def test_a_name_after_a_bare_comma_in_a_named_call_is_not_code() -> None:
    assert redact("f(token=tok, secret=sec)") == "f(token=tok, secret=sec)"
    assert redact("f(token=tok,secret=sec)") == "f(token=tok,[secret removed]"
    assert redact("x(1),secret=sec") == "x(1),[secret removed]"
    assert redact("x(1), secret=sec") == "x(1), [secret removed]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            '{"cmd": "psql\\u0020password=hunter2 -h db',
            '{"cmd": "psql\\u0020[secret removed] -h db',
        ),
        ("a=1\\u0026token=HUNTER2", "a=1\\u0026[secret removed]"),
        ("next_page_token=ab\\u002cpassword=HUNTER2", "next_page_token=ab\\u002c[secret removed]"),
        # An escaped letter is a break too
        ("ab\\u0041password=HUNTER2", "ab\\u0041[secret removed]"),
    ],
)
def test_a_name_begins_after_a_raw_unicode_escape(text: str, expected: str) -> None:
    assert set(redact_in_each_form(text).values()) == {expected}
    assert [rule for _, _, rule in spans(text)] == ["form-field"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("next_page_token=ab%2Cpassword=HUNTER2", "next_page_token=ab%2C[secret removed]"),
        ("q=a%26token=HUNTER2", "q=a%26[secret removed]"),
        ("q=a%3bsecret=HUNTER2", "q=a%3b[secret removed]"),
        ("SELECT%20password=HUNTER2", "SELECT%20[secret removed]"),
        ("a%7Capi_key=HUNTER2", "a%7C[secret removed]"),
        # With a _ after it, the 2C is read as the start of the name
        ("next_page_token=ab%2C_password=HUNTER2", "next_page_token=ab%[secret removed]"),
    ],
)
def test_a_name_begins_after_a_url_encoded_separator(text: str, expected: str) -> None:
    assert set(redact_in_each_form(text).values()) == {expected}
    assert [rule for _, _, rule in spans(text)] == ["form-field"]


def test_an_escaped_letter_inside_a_name_is_read_only_once_the_json_is_read() -> None:
    text = "p\\u0061ssword=HUNTER2"
    assert redact(text) == text
    assert redact('{"l": "' + text + '"}') == '{"l": "[secret removed]"}'


def test_a_backslash_n_or_r_ends_a_value_and_other_backslashes_are_in_it() -> None:
    assert redact(r"password=ab\ncd") == r"[secret removed]\ncd"
    assert redact(r"password=ab\rcd") == r"[secret removed]\rcd"
    assert redact(r"password=ab\tcd ok") == "[secret removed] ok"
    assert redact("password=ab\\$cd\\") == REMOVED


@pytest.mark.parametrize("quote", ['"', "'"])
def test_an_escaped_quote_with_more_of_the_value_after_it_is_in_the_value(quote: str) -> None:
    assert redact(f"x password=abc\\{quote}2zz y") == "x [secret removed] y"
    # A quote that closes an escaped string ends the value.
    assert redact(r"{\"password=abc\":1}") == r"{\"[secret removed]\":1}"
    assert redact(r"{\"a\":\"password=abc\",\"b\":1}") == r"{\"a\":\"[secret removed]\",\"b\":1}"


def test_an_unclosed_quote_hides_no_later_secret() -> None:
    assert redact('password="abc token="hunter2" end') == "[secret removed] [secret removed] end"


def test_a_backslash_n_in_a_string_read_out_of_json_is_in_the_value() -> None:
    """There it is a backslash and a letter, as in a Windows path."""
    assert redact(r'{"q": "password=C:\\new2zz"}') == '{"q": "[secret removed]"}'
    assert redact(r'{"q": "password=None\\n2zz"}') == '{"q": "[secret removed]"}'
    # A real line break still ends the value.
    assert redact(r'{"q": "password=abc\nuser=bob"}') == r'{"q": "[secret removed]\nuser=bob"}'


def test_a_whole_json_string_literal_is_read_as_json() -> None:
    """Its backslash n is a line break, so it ends the value, as docs/security.md says."""
    text = r'"password=C:\newhunt1"'
    assert set(redact_in_each_form(text).values()) == {r'"[secret removed]\newhunt1"'}


def test_a_quote_in_a_string_read_out_of_json_is_in_the_value() -> None:
    assert redact(r'"password=abc\"2zz"') == '"[secret removed]"'
    assert redact(r'{"q": "password=abc\"2zz"}') == '{"q": "[secret removed]"}'
    # A name inside a quote is closed by that quote.
    assert redact(r'"say \"token=abc\"now"') == r'"say \"[secret removed]\"now"'


# A secret right after a harmless value or a Bearer token

HARMLESS_VALUES = [
    "next_page_token=a",
    "is_secret=True",
    "eos_token=x",
    "cursor_token=Q2F",
    "f(token=tok",
    "f(token=tok)",
]
BEARER_TOKENS = [
    "Bearer " + "R" * 20,
    "bearer\t" + "R" * 16,
    "Authorization: Bearer " + "R" * 24,
    "Bearer " + "R" * 16 + "." + "R" * 8,
    "Bearer " + "R" * 20 + "==",
]
ESCAPES_AND_QUOTES = ['\\"', "\\'", "\\n", "\\r", '"', "'"]
ENCODED_SEPARATORS = [
    *("%2C", "%2c", "%26", "%3B", "%3b", "%20", "%7C", "%7c"),
    *("\\u0020", "\\u002c", "\\u002C", "\\u0041", "\\u00e9"),
]
# Each secret as it is written, and the part that must never be left.
FIELDS = [("password=HUNTER2", "HUNTER2"), ("token=HUNTER2", "HUNTER2")]
KEYS = [
    ("sk-" + "Q" * 24, "Q" * 24),
    ("AKIA" + "Q" * 16, "Q" * 16),
    ("ghp_" + "Q" * 36, "Q" * 36),
    ("Bearer " + "Q" * 20, "Q" * 20),
    ("Authorization: Basic UVFRUVFRUVFRUQ==", "UVFRUVFRUVFRUQ"),
    ("eyJ" + "Q" * 10 + ".eyJ" + "Q" * 10 + "." + "Q" * 10, "Q" * 10),
]
# A field name needs a separator before it. A key is found anywhere, even right after a letter.
SEPARATED_SECRETS = [
    *(
        (separator + text, secret)
        for separator in [*",.-/|=:;)%&+~@[{ \t", "%20", "b,", "b.", "b/", "b=", "b:", "b)", "b&"]
        for text, secret in FIELDS + KEYS
    ),
    *((before + text, secret) for before in ("", "b", "(", ", ") for text, secret in KEYS),
]


def test_no_kept_value_shields_a_secret_after_an_escape_and_any_glue() -> None:
    for harmless in HARMLESS_VALUES:
        for ending, secret in SEPARATED_SECRETS:
            for form, output in redact_in_each_form(harmless + ending).items():
                assert secret not in output, (form, harmless + ending)
                if not harmless.startswith("f("):
                    assert output.startswith(harmless), (form, harmless + ending)
        for escape in ESCAPES_AND_QUOTES:
            for ending, secret in SEPARATED_SECRETS + FIELDS:
                for form, output in redact_in_each_form(harmless + escape + ending).items():
                    assert secret not in output, (form, harmless + escape + ending)
                    if not harmless.startswith("f("):
                        name = harmless.partition("=")[0]
                        assert output.startswith(name), (form, harmless + escape + ending)


def test_no_secret_hides_behind_an_escaped_or_encoded_separator() -> None:
    for before in ["", "psql", '{"cmd": "psql', *HARMLESS_VALUES, *BEARER_TOKENS]:
        for separator in ENCODED_SEPARATORS:
            for glue in ("", ",", " ", "/", "b,"):
                for secret_text, secret in FIELDS + KEYS:
                    text = before + separator + glue + secret_text
                    for form, output in redact_in_each_form(text).items():
                        assert secret not in output, (form, text)


def test_a_bearer_token_shields_no_secret_glued_after_it() -> None:
    for token in BEARER_TOKENS:
        for ending, secret in SEPARATED_SECRETS:
            for form, output in redact_in_each_form(token + ending).items():
                assert secret not in output, (form, token + ending)
                assert "R" * 16 not in output, (form, token + ending)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Bearer " + "Q" * 20 + "Authorization: Basic UVFRUVFRUVFRUQ==", REMOVED),
        ("Bearer " + "Q" * 20 + "sk-" + "Q" * 20, REMOVED),
        ("Bearer " + "Q" * 20 + "==password=HUNTER2", REMOVED),
        ("Bearer " + "Q" * 16 + ".token=<QQQQ x> ok", "[secret removed] ok"),
        ("Bearer " + "Q" * 16 + "/bearer " + "R" * 16 + " ok", "[secret removed] ok"),
        ("Bearer " + "Q" * 20 + "-Illegal header value x", REMOVED),
        ("Bearer " + "Q" * 20 + " ok", "[secret removed] ok"),
    ],
)
def test_what_starts_inside_a_bearer_token_is_read_again(text: str, expected: str) -> None:
    assert set(redact_in_each_form(text).values()) == {expected}
    assert [rule for _, _, rule in spans(text)] == ["bearer-token"]


@pytest.mark.parametrize(
    ("text", "expected", "rule"),
    [
        ("next_page_token=ab,password=X", "next_page_token=ab,[secret removed]", "form-field"),
        ("is_secret=True,token=hunter2", "is_secret=True,[secret removed]", "form-field"),
        ("f(token=tok,password=hunter2)", "f(token=tok,[secret removed]", "form-field"),
        ("eos_token=x|sk-" + "Q" * 24, "eos_token=x|[secret removed]", "openai-key"),
        ("cursor_token=Q2F/AKIA" + "Q" * 16, "cursor_token=Q2F/[secret removed]", "aws-access-key"),
        (
            "next_page_token=a.Bearer " + "Q" * 20,
            "next_page_token=a.[secret removed]",
            "bearer-token",
        ),
        ("f(token=ghp_" + "Q" * 36 + ")", "f(token=[secret removed])", "github-token"),
    ],
)
def test_a_kept_value_ends_where_a_field_or_a_key_shape_begins_in_it(
    text: str, expected: str, rule: str
) -> None:
    assert set(redact_in_each_form(text).values()) == {expected}
    assert [found for _, _, found in spans(text)] == [rule]


def test_a_field_name_begins_in_a_kept_value_as_it_does_anywhere_else() -> None:
    assert redact("next_page_token=a/token=b") == "next_page_token=a/[secret removed]"
    # Here a_token is read as the name.
    assert redact("next_page_token=a_token=b") == "next_page_token=[secret removed]"
    assert redact("next_page_token=ab" + "sk-" + "Q" * 20) == "next_page_token=ab[secret removed]"


def test_every_key_shape_starts_where_a_kept_value_is_cut() -> None:
    """A kind of secret that starts anywhere else could hide inside a kept value."""
    for text in [*SAMPLES.values(), *mixed_texts()]:
        for found in redact_module.patterns().finditer(text):
            assert redact_module.shape_or_name().match(text, found.start()), text


def test_the_new_secrets_leave_what_the_other_passes_remove_as_it_was() -> None:
    """Each part of a text is cleaned as it would be alone, whatever is beside it."""
    rng = random.Random(20261112)
    parts = [*(text for text, _ in WRITTEN_SECRETS), *mixed_texts()[:400]]
    for _ in range(1000):
        chosen = rng.choices(parts, k=rng.randint(2, 6))
        expected = "\n# ".join(redact(part) for part in chosen)
        assert redact("\n# ".join(chosen)) == expected


# JSON and Python values


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"Authorization": "Basic dXNlcjpwYXNz"}', '{"Authorization": "[secret removed]"}'),
        ('{"Authorization ": "Basic dXNlcjpwYXNz"}', '{"Authorization ": "[secret removed]"}'),
        (
            '{"Proxy-Authorization": "Basic dXNlcjpwYXNzd29yZA=="}',
            '{"Proxy-Authorization": "[secret removed]"}',
        ),
        (
            '[["authorization", "Basic dXNlcjpwYXNz"]]',
            '[["authorization", "[secret removed]"]]',
        ),
        (
            '{"name": "Authorization", "value": "Basic dXNlcjpwYXNz"}',
            '{"name": "Authorization", "value": "[secret removed]"}',
        ),
        ('{"s": "p\\u0061ssword=hunter2"}', '{"s": "[secret removed]"}'),
        ('{"s": "password\\u003dhunter2"}', '{"s": "[secret removed]"}'),
        ('{"s": "x password=p\\u00e4ss"}', '{"s": "x [secret removed]"}'),
    ],
)
def test_a_name_and_value_that_are_two_strings_in_json_are_judged_together(
    text: str, expected: str
) -> None:
    assert redact(text) == expected


HEADER_SHAPES: list[tuple[object, list[str]]] = [
    ({"headers": [{"name": "Authorization", "value": BASIC}]}, ["pattern"]),
    ([["Authorization", BASIC], ["x", "y"]], ["pattern"]),
    ({"name": "authorization", "value": BASIC}, ["pattern"]),
    ({"field": "Proxy-Authorization", "values": [BASIC, "other"]}, ["pattern"]),
    ({"rawHeaders": ["Host", "x", "Authorization", BASIC, "Accept", "*/*"]}, ["pattern"]),
    ([{"Key": "Authorization", "Value": [BASIC]}], ["pattern"]),
    ([{"Name": "Authorization", "Value": BASIC}], ["pattern"]),
    ({"header": "Authorization", "value": BASIC}, ["pattern"]),
    (["Authorization", [BASIC]], ["pattern"]),
    # A key that names a secret is also caught by its name, so these are reported twice.
    ({"Authorization": [BASIC], "n": 1}, ["pattern", "key_name"]),
    ({"env": {"HTTP_AUTHORIZATION": BASIC}}, ["pattern", "key_name"]),
    ({"X-Forwarded-Authorization": BASIC}, ["pattern", "key_name"]),
    ({"Authorization:": BASIC}, ["pattern", "key_name"]),
]


@pytest.mark.parametrize(("value", "rules"), HEADER_SHAPES)
def test_a_basic_header_is_removed_from_python_values_and_from_json_text(
    value: object, rules: list[str]
) -> None:
    text = json.dumps(value)
    expected = text.replace(BASIC, REMOVED)
    assert redact(text) == expected
    cleaned, removed = capture.clean(value)
    assert json.dumps(cleaned) == expected
    assert [entry["rule"] for entry in removed] == rules


@pytest.mark.parametrize(
    "value",
    [
        {"Host": BASIC},
        ["Accept", BASIC],
        {"name": "Host", "value": BASIC},
        {"author": BASIC},
    ],
)
def test_a_basic_value_under_another_name_is_kept(value: object) -> None:
    assert redact(json.dumps(value)) == json.dumps(value)
    assert capture.clean(value) == (value, [])


def test_objects_beside_a_basic_value_and_pascal_case_labels_on_both_paths() -> None:
    beside = {"note": "password=hunter2", "n": 1}
    cleaned = {"note": REMOVED, "n": 1}
    for value, expected in (
        ({"Authorization": [beside, BASIC]}, {"Authorization": [cleaned, REMOVED]}),
        (
            {"Key": "Authorization", "Value": [beside, BASIC]},
            {"Key": "Authorization", "Value": [cleaned, REMOVED]},
        ),
    ):
        assert capture.clean(value)[0] == expected
        assert redact(json.dumps(value)) == json.dumps(expected)


def test_an_object_in_a_header_list_is_cleaned_and_keeps_its_numbers() -> None:
    text = (
        '{"name": "Authorization", "values": '
        '[{"url": "https://u:pw@h/x?token=abc", "n": 1}, "Basic dXNlcjpodW50ZXIy"]}'
    )
    assert redact(text) == (
        '{"name": "Authorization", "values": '
        '[{"url": "https://[removed]@h/x?[removed]", "n": 1}, "[secret removed]"]}'
    )


@pytest.mark.parametrize(
    "text",
    [
        '{"n": [1e400, 0.10, 123456789012345678901234567890, -0.0, 1E+2], "s": "token=abc"}',
        '{"a": 1, "s": "token=abc", "b": [1, 2]}',
        '{"a":1,"s":"token=abc","b":[1,2]}',
        ' {"s":"\u00e9 token=abc \u00e9"}\n',
        '{"s":"\\u00e9 token=abc \\u00e9"}',
    ],
)
def test_numbers_spacing_and_unicode_are_written_back_as_they_were(text: str) -> None:
    assert redact(text) == text.replace("token=abc", REMOVED)


def test_redacted_json_text_is_still_json() -> None:
    for text, removed in WRITTEN_SECRETS:
        cleaned = text.replace(removed, REMOVED)
        assert json.loads(redact(json.dumps(text))) == cleaned
        nested = {"a": text, "b": [text, 1], "c": {"d": text}}
        expected = {"a": cleaned, "b": [cleaned, 1], "c": {"d": cleaned}}
        assert json.loads(redact(json.dumps(nested))) == expected


def test_json_with_a_field_name_at_the_end_of_a_string_keeps_its_strings_apart() -> None:
    for text in ('{"a": "password=", "b": "x"}', '{"password=": "x"}', '["token=", "hello"]'):
        assert redact(text) == text
    assert redact('["token=abc", "hello"]') == '["[secret removed]", "hello"]'


def test_a_text_that_parsed_as_json_still_parses_if_writing_it_back_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def write_broken_json(*args: object) -> str:
        return '{"note": '

    def nest_too_deep(*args: object) -> str:
        raise RecursionError

    for encode in (write_broken_json, nest_too_deep):
        monkeypatch.setattr(redact_module, "encode", encode)
        assert redact('{"note": "token=abc", "n": 1}') == '"[secret removed]"'


def test_two_names_that_redact_alike_are_numbered_on_both_paths() -> None:
    names = {"token=abc": 1, "token=xyz": 2, "token=q": 3, "plain": 4}
    expected = {REMOVED: 1, "[secret removed] 2": 2, "[secret removed] 3": 3, "plain": 4}
    assert capture.clean(names)[0] == expected
    assert json.loads(redact(json.dumps(names))) == expected


# Random JSON with secrets at every depth, between quotes, escapes and brackets

SECRET_PLACES = [
    "password={v}",
    "token={v}&x=1",
    "DB_PASSWORD='{v}'",
    'export API_KEY="{v}"',
    'curl -d "token={v}"',
    "password%3D{v}",
    "password=<{v}>",
    "password=[secret removed]{v}",
    "password=C:\\new{v}",
    'password=abc\\"{v}',
    'next_page_token=x\\"password={v}',
    "next_page_token=x\\npassword={v}",
    'next_page_token=x"password={v}',
    "f(token=tok)\\npassword={v}",
    "Authorization: Basic {v}",
    "Bearer {v}{v}",
    "sk-proj-{v}{v}",
    "https://u:{v}@a.b/c?k=1",
]
JUNK = [
    *("\"'\\\n\t\r{[<>x ", "\\n", "\\\\", "\u00e9", "\u2028", "\U0001f600", ", ", ": ", ""),
    *("password=", "token=", "secret=", "api_key="),
]


def random_text(rng: random.Random, secrets: list[str]) -> str:
    """Junk and secrets joined at random. Each secret is added to secrets."""
    text = ""
    for _ in range(rng.randint(0, 5)):
        if rng.random() < 0.4:
            secret = f"hunt{rng.randrange(10**8, 10**9)}"
            secrets.append(secret)
            text += " " + rng.choice(SECRET_PLACES).format(v=secret) + " "
        else:
            text += rng.choice(JUNK)
    if text.startswith('"') and text.endswith('"') and "C:\\new" in text:
        # A whole JSON string literal ends a value at \n, a limit with its own test above.
        text = "x" + text
    return text


def random_json(rng: random.Random, secrets: list[str], depth: int = 0) -> object:
    kind = rng.random()
    if depth == 4 or kind < 0.4:
        return random_text(rng, secrets)
    if kind < 0.47:
        return rng.choice([1, 2.5, -3, 1e10, True, False, None])
    if kind < 0.55:
        secrets.append(BASIC)
        return rng.choice(HEADER_SHAPES)[0]
    if kind < 0.75:
        return [random_json(rng, secrets, depth + 1) for _ in range(rng.randint(0, 4))]
    return {
        random_text(rng, secrets): random_json(rng, secrets, depth + 1)
        for _ in range(rng.randint(0, 4))
    }


def without_strings(node: object) -> object:
    """Only the structure, which is the lengths, the numbers and the constants."""
    if isinstance(node, dict):
        return {
            i: without_strings(v) for i, v in enumerate(cast("dict[str, object]", node).values())
        }
    if isinstance(node, list):
        return [without_strings(value) for value in cast("list[object]", node)]
    return "text" if isinstance(node, str) else node


def test_redacted_json_parses_with_the_same_structure_and_no_seeded_secret() -> None:
    rng = random.Random(4646)
    for _ in range(2000):
        secrets: list[str] = []
        value = [random_json(rng, secrets)]
        for text in (
            json.dumps(value),
            json.dumps(value, ensure_ascii=False, separators=(",", ":")),
        ):
            output = redact(text)
            assert without_strings(json.loads(output)) == without_strings(value), text
            assert not [secret for secret in secrets if secret in output], text


def test_the_same_pair_judgement_holds_for_python_values_and_json_text() -> None:
    rng = random.Random(4747)
    for _ in range(2000):
        secrets: list[str] = []
        value = random_json(rng, secrets)
        cleaned = capture.clean(value)[0]
        assert without_strings(cleaned) == without_strings(value), value
        assert not [secret for secret in secrets if secret in json.dumps(cleaned)], value


# The quick check that skips texts with no secret


def escaped_json(text: str) -> str:
    """A JSON string whose backslashes and quotes are written as unicode escapes."""
    text = text.replace("\\", "\\u005c").replace('"', "\\u0022").replace("\n", "\\n")
    return f'"{text}"'


def test_the_quick_check_skips_no_text_that_holds_a_secret() -> None:
    rng = random.Random(20261120)
    texts = mixed_texts()
    for text in [*SAMPLES.values(), JWT, "https://u:pw@a.b"] * 40:
        if rng.random() < 0.5:
            text = "".join(rng.choice([letter.upper(), letter.lower()]) for letter in text)
        # A JSON string inside a JSON string, with some characters written as unicode escapes.
        for _ in range(rng.randint(1, 4)):
            text = rng.choice([json.dumps(text), json.dumps({"k": text}), escaped_json(text)])
            if rng.random() < 0.5:
                letter = rng.choice("=%/:s")
                text = text.replace(letter, f"\\u{ord(letter):04x}")
        texts.append(text)
    for text in texts:
        assert redacted(text) == redacted_by_every_pass(text), text


def test_a_lookalike_letter_never_matches_a_lowercase_pattern_the_pre_check_misses() -> None:
    lookalikes = "\u017f\u212a\u0130\u0131"  # long s, Kelvin sign, dotted and dotless i
    for sample in SAMPLES.values():
        for at in range(len(sample)):
            for letter in lookalikes:
                text = sample[:at] + letter + sample[at + 1 :]
                assert redacted(text) == redacted_by_every_pass(text), text


def test_a_text_with_no_secret_is_not_read_as_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every model request is checked, so an ordinary one must stay cheap."""

    def refuse(*args: object, **kwargs: object) -> object:
        raise AssertionError("an ordinary text was parsed")

    monkeypatch.setattr(json, "loads", refuse)
    for text in (
        '{"max_tokens": 9, "messages": ["the secret is out", 1]}',
        "password = x",
        '{"k": "{\\"k\\": \\"a\\\\nb\\"}"}',  # JSON inside JSON
    ):
        assert redacted(text) == (text, 0)


def test_the_quick_check_gives_up_early_on_a_large_text_of_backslashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_lengths: list[int] = []
    read_json = redact_module.read_json

    def counted_read(text: str) -> str:
        read_lengths.append(len(text))
        return read_json(text)

    monkeypatch.setattr(redact_module, "read_json", counted_read)
    assert redact_module.holds_candidate("\\\\" * 500_000)
    assert read_lengths == []

    # Just under the limit on backslashes, it reads at most three times the length of the text.
    text = ("\\" * 64 + "b" * 16320) * 64
    assert redact_module.holds_candidate(text)
    assert 0 < sum(read_lengths) <= 3 * len(text)


def test_read_json_reads_a_string_as_a_json_reader_does() -> None:
    rng = random.Random(20261121)
    for _ in range(3000):
        value = "".join(rng.choices('\\"/nu0a\n\t=\u00e9\u2028', k=rng.randint(0, 12)))
        written = json.dumps(value, ensure_ascii=rng.random() < 0.5)[1:-1]
        assert redact_module.read_json(written) == value, written
    # A lone backslash is kept.
    assert redact_module.read_json("a\\\\u0041 \\u0041 \\x") == "a\\u0041 A \\x"


# Speed

REPEATED_TEXTS = [
    ',token=a\\nb"token=a\\nb',
    ',next_page_token=a"token=b,is_secret=c"password=d',
    "is_secret=1,",
    "next_page_token=a",
    "is_secret=[removed]a,",
    "is_secret=1\\u002c",
    "next_page_token=a%7cnext_page_token=b%20",
    "bearer " + "Q" * 16 + "/",
    "Bearer " + "Q" * 16 + "xox",
    "Bearer " + "Q" * 16 + ".is_secret=1,",
    "Bearer " + "Q" * 16 + "Authorization",
    "f(a=1, token=t,",
    "g(token=tok, ",
]


@pytest.mark.parametrize("repeated", REPEATED_TEXTS)
def test_a_long_run_of_names_or_tokens_is_not_slow(repeated: str) -> None:
    text = repeated * (100_000 // len(repeated))
    started = time.monotonic()
    redact(text)
    capture.clean(text)
    # Takes about 0.3 s. Reading on to the end from each name takes 20 s or more.
    assert time.monotonic() - started < 8


@pytest.mark.parametrize(
    "body",
    [
        base64.urlsafe_b64encode(b"\n".join(b'{"n": %d}' % n for n in range(100_000))).decode(),
        base64.urlsafe_b64encode(b'~{"id":1}' * 200_000).decode(),
        "-eyJ" * 500_000,
    ],
    ids=["json lines", "aligned records", "repeated starts"],
)
def test_a_large_base64_body_is_not_slow(body: str) -> None:
    started = time.monotonic()
    redact(body)
    # Takes about 0.2 s. A scan that backtracks takes minutes.
    assert time.monotonic() - started < 30


# What is reported about a removal


def test_redacted_counts_each_place_it_removed_and_gives_the_same_text() -> None:
    text = f"sk-proj-a1B2c3D4e5F6g7H8i9J0 {JWT} https://a.b/c?token=x https://a.b/plain"
    assert redacted(text) == (redact(text), 3)
    assert redacted("nothing here") == ("nothing here", 0)


def test_redacted_gives_a_plain_str_even_when_no_pass_runs() -> None:
    """A subclass could have methods that give the secret back."""

    class Marked(str):
        pass

    for text in ("nothing here", "sk-" + "a" * 20):
        assert type(redact(Marked(text))) is str


@pytest.mark.parametrize(
    ("text", "places"),
    [
        (
            f"token {SAMPLES['ghp_']} and https://u:p@host/x?q=1 and {SAMPLES['bearer']}",
            [
                (SAMPLES["ghp_"], "github-token", REMOVED),
                ("://u:p@host/x?q=1", "url", "://[removed]@host/x?[removed]"),
                (SAMPLES["bearer"], "bearer-token", REMOVED),
            ],
        ),
        (
            f"see https://h/x?key={SAMPLES['sk-']} ok",
            [(f"://h/x?key={SAMPLES['sk-']}", "url", "://h/x?[removed]")],
        ),
        (f"a {JWT}", [(JWT, "jwt", REMOVED)]),
        ("x DB_PASSWORD=hunter2", [("DB_PASSWORD=hunter2", "form-field", REMOVED)]),
        # In JSON only the string that changes is a place.
        (
            ' {"a": "token=abc", "n": 1, "b": "plain"}',
            [('"token=abc"', "json", '"[secret removed]"')],
        ),
    ],
)
def test_a_replacement_names_its_place_its_rule_and_its_new_text(
    text: str, places: list[tuple[str, str, str]]
) -> None:
    found = replacements(text)
    assert [(text[p.start : p.end], p.rule, p.text) for p in found] == places


def test_spans_cover_exactly_what_redact_removes() -> None:
    secrets_after_values = [a + b for a in HARMLESS_VALUES for b, _ in SEPARATED_SECRETS]
    texts = [*mixed_texts(), *secrets_after_values, *(text for text, _ in WRITTEN_SECRETS)]
    for text in [*texts, *(json.dumps({"log": text}) for text in texts[:500])]:
        output, at = "", 0
        for place in replacements(text):
            assert at <= place.start <= place.end, text
            output += text[at : place.start] + place.text
            at = place.end
        assert output + text[at:] == redact(text), text


def test_the_rule_names_on_the_security_page_are_the_ones_in_messages() -> None:
    lines = SECURITY_PAGE.read_text().splitlines()
    line = next(line for line in lines if line.strip().startswith("Rule names in messages:"))
    names = {secret.name for secret in redact_module.SECRETS} | {"url", "jwt", "json", "secret"}
    assert set(re.findall(r"`([a-z-]+)`", line)) == names
