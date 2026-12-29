"""The scrimmage command starts here, then hands over to cli.py."""

import sys

from scrimmage import cli


def main() -> None:
    sys.exit(cli.main())
