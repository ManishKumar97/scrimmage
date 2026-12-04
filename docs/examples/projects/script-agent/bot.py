"""The bot as a script: python bot.py "question". It prints its answer, then starts a child."""

import subprocess
import sys

from shop.agent import answer


def main() -> None:
    print(answer(sys.argv[1]), flush=True)
    subprocess.run([sys.executable, "notify.py", "1234"], check=True)


if __name__ == "__main__":
    main()
