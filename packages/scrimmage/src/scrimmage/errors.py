"""The errors Scrimmage raises, and the links to its docs that messages show."""

DOCS_SITE = "https://manishkumar97.github.io/scrimmage/"


def docs_url(page: str) -> str:
    """Return the published page of a docs file, such as configuration."""
    return f"{DOCS_SITE}{page}/"


class ScrimmageError(Exception):
    """The base of every error Scrimmage raises."""


class ConfigError(ScrimmageError):
    """The mistakes found in scrimmage.toml. Each one names its table and key."""

    def __init__(self, *problems: str) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems
