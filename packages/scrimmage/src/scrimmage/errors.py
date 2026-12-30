"""The errors Scrimmage raises."""


class ScrimmageError(Exception):
    """The base of every error Scrimmage raises."""


class ConfigError(ScrimmageError):
    """The mistakes found in scrimmage.toml. Each one names its table and key."""

    def __init__(self, *problems: str) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems
