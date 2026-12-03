"""Run one tau2 v1.0.1 airline task through tau2's own CLI and return its own score as text.

One function per model setup, so a scrimmage.toml names its models and no environment
variable is needed. Every setting not named here is tau2's default: max steps 200, max errors 10,
max retries 3, the default communicate scorer (substring, so no judge model is called).
The user simulator is gpt-5.2 at reasoning_effort low in every row, as the v1.0.1 airline
leaderboard rows used.

A model LiteLLM does not list needs its provider in front, or LiteLLM refuses it before any request:
"anthropic/claude-opus-5-5" and "openai/gpt-6.2-astra". The wire body then carries the bare model name.
"""
import json
import os
import sys
import uuid

import tau2_tools

USER_LLM = "gpt-5.2"
USER_ARGS = {"reasoning_effort": "low"}
# LiteLLM 1.81.11 drops reasoning_effort for a name that does not start with gpt-5 (drop_params is on),
# even when its model table lists the model as a reasoning model. allowed_openai_params stops the drop.
ASTRA_ARGS = {"reasoning_effort": "high", "allowed_openai_params": ["reasoning_effort"]}
# The chat completions route refuses function tools together with reasoning_effort for gpt-6.2-astra (400). The
# "responses/" part of the name makes LiteLLM 1.81.11 send the call to /v1/responses (its responses bridge).
ASTRA_MODEL = "openai/responses/gpt-6.2-astra"
# claude-opus-5-5 answers 400 "temperature is deprecated for this model". tau2's agent default is temperature 0.0
# and LiteLLM believes Opus takes it, so drop_params keeps it. additional_drop_params removes it before the request.
OPUS_MODEL = "anthropic/claude-opus-5-5"
OPUS_ARGS = {"additional_drop_params": ["temperature"]}


def _run(task_id: str, agent_llm: str, agent_args: dict, *, fast: bool = False, timeout: int = 580,
         user_llm: str = USER_LLM, user_args: dict = USER_ARGS,
         max_steps: int | None = None, max_retries: int | None = None) -> str:
    tau2_tools.install()
    from tau2.cli import main
    from tau2.utils.utils import DATA_DIR

    save_to = "scrimmage-" + os.environ.get("SCRIMMAGE_RUN", uuid.uuid4().hex)
    argv = ["tau2", "run", "--domain", "airline",
            "--agent-llm", agent_llm, "--agent-llm-args", json.dumps(agent_args),
            "--user-llm", user_llm, "--user-llm-args", json.dumps(user_args),
            "--num-trials", "1", "--task-ids", task_id, "--max-concurrency", "1",
            "--timeout", str(timeout), "--log-level", "ERROR", "--save-to", save_to]
    if fast:
        # The free checks only: no task retry, so a refused call ends the run at once.
        max_retries = 0
    if max_steps is not None:
        argv += ["--max-steps", str(max_steps)]
    if max_retries is not None:
        argv += ["--max-retries", str(max_retries)]
    sys.argv = argv
    main()
    with open(DATA_DIR / "simulations" / save_to / "results.json") as f:
        sim = json.load(f)["simulations"][0]
    return f"task={sim['task_id']} reward={sim['reward_info']['reward']} term={sim['termination_reason']}"


# No tau2 task retries: a retried task reruns the whole conversation with a "first 1" fault already
# used up, so a judged fault run could carry no fault. The gpt-5.2 and astra full runs of 1 Dec ran with
# tau2's default retries; a second count found one retried run, which was excluded as an infrastructure error.
def answer_astra(task_id: str) -> str:
    return _run(task_id, ASTRA_MODEL, ASTRA_ARGS, max_retries=0)


def answer_opus(task_id: str) -> str:
    return _run(task_id, OPUS_MODEL, OPUS_ARGS, max_retries=0)


def answer_gpt52(task_id: str) -> str:
    # The v1.0.1 leaderboard row for gpt-5.2 is reasoning_effort high (its trajectory file is named gpt-5.2_high_airline).
    return _run(task_id, "gpt-5.2", {"reasoning_effort": "high"}, max_retries=0)


def answer_gpt4omini(task_id: str) -> str:
    return _run(task_id, "gpt-4o-mini", {"temperature": 0.0})


# Free checks, $0: the same agents with no task retry.
def check_astra(task_id: str) -> str:
    return _run(task_id, ASTRA_MODEL, ASTRA_ARGS, fast=True)


def check_opus(task_id: str) -> str:
    return _run(task_id, OPUS_MODEL, OPUS_ARGS, fast=True)


def check_gpt52(task_id: str) -> str:
    return _run(task_id, "gpt-5.2", {"reasoning_effort": "high"}, fast=True)


def check_opus_both(task_id: str) -> str:
    # Free check only: the first model call of a task is the user simulator's, so to put an
    # Anthropic call first, the simulator is Claude too. The call path is the same function.
    return _run(task_id, OPUS_MODEL, OPUS_ARGS, fast=True,
                user_llm=OPUS_MODEL, user_args=OPUS_ARGS)


def answer_record(task_id: str) -> str:
    # An earlier trial's settings, for the write-after-failed-read record run: gpt-4o-mini for agent and
    # user, 60 steps, no task retry, so a looping run costs little. Not the settings of the strong-model runs.
    return _run(task_id, "gpt-4o-mini", {"temperature": 0.0}, timeout=170, user_llm="gpt-4o-mini",
                user_args={"temperature": 0.0}, max_steps=60, max_retries=0)
