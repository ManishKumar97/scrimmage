"""A child process. It prints nothing, so the bot's answer stays the last line printed."""

import sys

from shop import tools

tools.notify_customer(sys.argv[1])
