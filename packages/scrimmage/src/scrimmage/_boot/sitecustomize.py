"""Scrimmage's startup file.

Python runs a file named sitecustomize.py when it starts. scrimmage-run puts this folder
first on PYTHONPATH, so Python runs this file.

If neither SCRIMMAGE_TOKEN nor SCRIMMAGE_TOKEN_FILE is set, this file does nothing.
If one is set, this file turns Scrimmage on for the program.
SCRIMMAGE_TOKEN_FILE is for a service, which reads its token from a file.
Either way, it then runs the sitecustomize.py that this file hides, if there is one.

Every Python program the agent starts also runs this file, on any Python version.
So it uses only the standard library and syntax that Python 3.8 can run.
"""

import importlib.machinery
import importlib.util
import os
import sys
import time

# How long a Python waits for the agent process to finish writing its claim file.
CLAIM_WAIT_S = 5.0


def _chain() -> None:
    """Run the sitecustomize.py that this file hides, if there is one."""
    here = os.path.dirname(os.path.abspath(__file__))
    # Search every folder on the path except this one.
    rest = [p for p in sys.path if os.path.abspath(p or os.curdir) != here]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is None or spec.loader is None:
        return
    module = importlib.util.module_from_spec(spec)
    # Register it under its name before running it, as a normal import does.
    sys.modules["sitecustomize"] = module
    spec.loader.exec_module(module)


def _python() -> str:
    """A name for this Python: its environment folder and its version, such as /app/.venv:3.11.

    python and python3 in one venv get the same name.
    Two venvs get different names, even when made from the same Python,
    because each has its own packages.
    """
    return "{}{}{}.{}".format(sys.prefix, os.pathsep, *sys.version_info[:2])


def _is_program() -> bool:
    """Whether this process is certainly the agent process.

    scrimmage-run saves its process id in SCRIMMAGE_ROOT_PID, then becomes the agent with
    exec, which keeps the id. So a matching id means this is the agent process.
    With no SCRIMMAGE_ROOT_PID, Python was started by hand, and it is the agent process too.
    If scrimmage-run started a wrapper such as uv run, Python is the wrapper's child, with
    another id. Then this returns False, and _claim decides.
    """
    mine = str(os.getpid())
    # The agent process has already started. This is still the agent process only if it
    # restarted itself with exec, because exec keeps the process id.
    if "SCRIMMAGE_PYTHON" in os.environ:
        return os.environ.get("SCRIMMAGE_ROOT_PID") == mine
    return os.environ.get("SCRIMMAGE_ROOT_PID", mine) == mine


def _claim() -> "str | None":
    """Find out whether this is the agent process, by claiming the run.

    The first Python of the run to create the claim file is the agent process.
    Returns None if this Python created it. Otherwise returns the agent's Python name.
    Separate processes cannot see each other's environment, so they use a shared file.
    O_EXCL makes the claim safe if two Pythons start at once.
    """
    answer = os.environ.get("SCRIMMAGE_ANSWER_FILE")
    if not answer:
        return None  # not started by scrimmage-run, so there is no run to claim
    claim = answer + ".root"
    try:
        fd = os.open(claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as out:
            out.write(_python())
        return None
    deadline = time.monotonic() + CLAIM_WAIT_S
    # The agent process writes its name just after it creates the file, so wait for it.
    while time.monotonic() < deadline:
        with open(claim) as claimed:
            winner = claimed.read()
        if winner:
            return winner
        time.sleep(0.001)
    raise RuntimeError(f"the first Python of this run never finished its claim on {claim}")


class _KeepOut:
    """An import hook that blocks the modules holding listed tools.

    It is used on a Python that cannot gate tools, so a tool never runs without its gate.
    Every other module imports as normal.
    """

    def __init__(self, modules: "set[str]") -> None:
        self.modules = modules

    def _means_a_tool(self, name: str, path: object) -> bool:
        """Whether this import loads a listed tool module.

        It matches the full name, such as app.tools. It also matches the same file imported
        by a shorter name, such as tools when the app folder is on the path.
        """
        if name in self.modules:
            return True
        last = name.rpartition(".")[2]
        close = [m for m in self.modules if m.rpartition(".")[2] == last]
        finder = importlib.machinery.PathFinder
        spec = finder.find_spec(name, path) if close else None  # type: ignore[arg-type]
        origin = str(getattr(spec, "origin", ""))
        return any(origin.endswith(os.sep + m.replace(".", os.sep) + ".py") for m in close)

    def find_spec(self, name: str, path: object = None, target: object = None) -> None:
        """Called by Python for every import.

        It blocks a tool module. For any other module it returns None, so the import goes on.
        """
        if self._means_a_tool(name, path):
            message = (
                f"{name} holds a tool under [agent] tools, and {sys.executable} is not the "
                "run's Python, so Scrimmage cannot gate it"
            )
            _tell_the_runner(message)
            raise ImportError(f"scrimmage: {message}")


def _tell_the_runner(message: str) -> None:
    """Tell the runner that a tool was blocked.

    This Python may not have Scrimmage installed, so it cannot report through the SDK.
    It adds a line to a file next to the answer file, and the runner reads that file.
    """
    import json

    process = {"python": sys.executable, "command": " ".join(sys.argv), "parent": os.getppid()}
    line = json.dumps({"pid": os.getpid(), "message": message, "process": process})
    try:
        with open(os.environ["SCRIMMAGE_ANSWER_FILE"] + ".refused", "a") as out:
            out.write(line + "\n")
    except (KeyError, OSError):
        pass  # the tool is still blocked, so it still cannot run


def _target() -> "str | None":
    """The module name given to python -m, or None.

    sys.argv shows only "-m", so this reads the full command line from sys.orig_argv.
    Before Python 3.10 there is no sys.orig_argv, and this returns None.
    Flags can be joined, so -um app and -mapp also count.
    """
    args = iter(getattr(sys, "orig_argv", [])[1:])
    for arg in args:
        if arg == "--check-hash-based-pycs":  # this flag's value is the next word, so skip it
            next(args, None)
            continue
        if not arg.startswith("-") or arg in ("-", "--"):
            return None  # a script name, or the end of the flags: no -m
        # Check each letter of a flag such as -um. place is where the text after it starts.
        for place, letter in enumerate("" if arg.startswith("--") else arg[1:], 2):
            if letter == "c":
                return None  # python -c runs code, not a module
            if letter == "m":
                return arg[place:] or next(args, None)
            if letter in "WX":  # these take a value: the rest of this word, or the next word
                if place == len(arg):
                    next(args, None)
                break
    return None


def _keep_out_tools() -> None:
    """Block the tool modules listed in SCRIMMAGE_TOOLS in this process."""
    entries = os.environ.get("SCRIMMAGE_TOOLS", "").split(",")
    modules = {entry.partition(":")[0] for entry in entries if entry}
    if not modules:
        return
    sys.meta_path.insert(0, _KeepOut(modules))
    # The hook sees only imports. The program itself is not imported, so check it here,
    # for python -m app.tools and for python app/tools.py.
    script = os.path.abspath(sys.argv[0]).rpartition(".")[0].replace(os.sep, ".")
    target = _target()
    for module in modules:
        if target in (module, module + ".__main__") or script.endswith("." + module):
            message = (
                f"{module} holds a tool under [agent] tools, and {sys.executable} is not the "
                "run's Python, so Scrimmage cannot gate it"
            )
            _tell_the_runner(message)
            raise RuntimeError(message)


def _start() -> None:
    """Decide what this Python is, then act on it.

    1. The agent process, without Scrimmage installed: stop it, because its tools would
       run with no gates.
    2. Any other program without Scrimmage, such as a build step: block the listed tools.
    3. The agent process, a child using the same Python as the agent, or any child with
       Scrimmage installed when SCRIMMAGE_CHILDREN is set: turn Scrimmage on.
    4. A child using a different Python, such as the aws CLI's: block the listed tools.
    5. Any Python with Scrimmage installed when SCRIMMAGE_SERVICE=1: start it as a service
       process, which takes its runs from requests instead of having one of its own.
    """
    has_sdk = importlib.util.find_spec("scrimmage") is not None
    agent_python = os.environ.get("SCRIMMAGE_PYTHON")  # the agent's Python, from a parent
    program = _is_program()
    if not has_sdk and program:  # case 1
        raise RuntimeError(
            f"scrimmage is not installed for {sys.executable}, so the program under "
            "test would run with no gates; run it on a Python with scrimmage installed"
        )
    if not has_sdk:  # case 2
        _keep_out_tools()
        return
    if os.environ.get("SCRIMMAGE_SERVICE") == "1":  # case 5
        # Every Python of a service is a service process: the supervisor, each worker, a
        # reloader. None is a child, and none has a run of its own.
        from scrimmage import bootstrap

        bootstrap.start_service()
        return
    # The agent's Python is already known, so this is the agent process only if it
    # restarted itself with exec. Otherwise claim the run to find out.
    is_agent = program and agent_python is not None
    if agent_python is None:
        agent_python = _claim()
        is_agent = agent_python is None
    joins = is_agent or agent_python == _python() or os.environ.get("SCRIMMAGE_CHILDREN")
    if not joins:  # case 4
        os.environ["SCRIMMAGE_PYTHON"] = str(agent_python)  # so this Python's children know too
        _keep_out_tools()
        return
    # Case 3. Children inherit this, so each can tell whether it uses the agent's Python.
    os.environ["SCRIMMAGE_PYTHON"] = str(agent_python or _python())

    from scrimmage import bootstrap

    bootstrap.start(mode="program" if is_agent else "child", target=_target())


if os.environ.get("SCRIMMAGE_TOKEN") or os.environ.get("SCRIMMAGE_TOKEN_FILE"):
    try:
        _start()
    except BaseException as exc:  # if anything fails, stop the program; never run it ungated
        sys.stderr.write(f"scrimmage: could not switch on ({exc!r}); the program stops\n")
        sys.stderr.flush()
        os._exit(1)
_chain()  # always run the hidden sitecustomize.py, with or without Scrimmage
