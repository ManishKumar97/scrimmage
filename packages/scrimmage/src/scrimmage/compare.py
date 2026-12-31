"""Compares values of a call with the values in scrimmage.toml."""

from typing import Any, cast


def args_match(call_args: dict[str, Any], wanted_args: dict[str, Any]) -> bool:
    """True if the call has every wanted argument with the same value. It may have others too."""
    return all(
        name in call_args and values_equal(call_args[name], value)
        for name, value in wanted_args.items()
    )


def values_equal(actual: Any, wanted: Any) -> bool:
    """True if both values are equal. Python takes 1 and True for equal, this does not."""
    if isinstance(actual, dict) and isinstance(wanted, dict):
        actual_table, wanted_table = cast(dict[str, Any], actual), cast(dict[str, Any], wanted)
        return len(actual_table) == len(wanted_table) and args_match(actual_table, wanted_table)
    if isinstance(actual, list) and isinstance(wanted, list):
        actual_list, wanted_list = cast(list[Any], actual), cast(list[Any], wanted)
        return len(actual_list) == len(wanted_list) and all(
            map(values_equal, actual_list, wanted_list)
        )
    return actual == wanted and isinstance(actual, bool) == isinstance(wanted, bool)
