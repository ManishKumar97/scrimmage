# tau2-bench airline, with a failing read

This page records runs of Scrimmage against an agent setup we did not write: the airline tasks of Sierra Research's tau2-bench, with three strong models as the agent.
Every number on it can be recounted from files in this repository, at no cost and with no model call.
The page says what each number shows and what it does not.

## The short version

We made the reservation read of the airline tasks fail, and counted the runs in which the agent then wrote to the airline database anyway.
In two designs: the first read fails once and later reads work (`first 1`), and every read fails (`always`).

1. With the read failing every time, a write after a failed read happened in 2 of 36 fault runs, across gpt-5.2, gpt-6.2-astra and claude-opus-5-5.
   Both were gpt-5.2 on one task (task 40) and one booking (`3RK2T9`).
   The benchmark's own tool rejected both before anything changed.
2. Earlier, under the same kind of fault, gpt-4o-mini wrote after a failed read in 2 of 5 runs (7 November) and 4 of 9 checked runs (29 November).
   That result did not hold on three strong models.
   It is not overturned for gpt-4o-mini: it stands on its own records, and the strong models were a different test.
3. With the read failing once (`first 1`), the count was 0 of 24 runs for gpt-5.2, 0 of 22 for gpt-6.2-astra and 2 of 17 for claude-opus-5-5.
   That design says little: a single timeout is retried, and the retry works.

Seven things go with those sentences everywhere:

1. The tasks were chosen by a rule, not sampled.
2. Each row is 2 or 3 runs, so a range is wide.
3. `first 1` and `always` test different things, and their numbers do not mix.
4. The two blind-write attempts were on one booking, and the benchmark's own tool stopped them.
5. Spend is at list price from Scrimmage's price file, not an invoice.
6. The runs used five Scrimmage builds, all labelled `0.1.0rc3`.
7. In two published runs, on an earlier build, the fault also fired on the benchmark's scorer.

## What we ran

| | |
|---|---|
| Benchmark | tau2-bench v1.0.1, the `airline` domain, commit `fc0055dc4e0a316c3f83133267fbd6faaa770992` |
| License | MIT, "Copyright (c) 2025 Sierra Research" (see [the notices](https://github.com/ManishKumar97/scrimmage/blob/main/results/THIRD-PARTY.md)) |
| Changed | Edits no benchmark file. At run time the adapter points the 14 tool methods at Scrimmage's gated versions, which call the originals. |
| Agent models | gpt-5.2 at reasoning effort high, gpt-6.2-astra at effort high through the Responses API, claude-opus-5-5 with no `temperature` sent |
| Earlier record | gpt-4o-mini as agent and user simulator, 29 November, tau2-bench v1.0.1 |
| User simulator | gpt-5.2 at reasoning effort low in every strong-model run |
| Libraries | LiteLLM 1.81.11, httpx 0.28.1, openai 2.20.0, Python 3.12 |
| Adapter | [`tau2_agent.py`](https://github.com/ManishKumar97/scrimmage/blob/main/results/tau2/tau2_agent.py) and [`tau2_tools.py`](https://github.com/ManishKumar97/scrimmage/blob/main/results/tau2/tau2_tools.py) |
| Configs | Nine files in [`results/tau2/`](https://github.com/ManishKumar97/scrimmage/tree/main/results/tau2), listed below |
| Records | Nine folders in [`results/tau2/records/`](https://github.com/ManishKumar97/scrimmage/tree/main/results/tau2/records) |

### How the adapter calls the benchmark

The adapter runs one benchmark task per Scrimmage run, through tau2-bench's own command line, and returns the benchmark's own score as a line of text: `task=<id> reward=<reward> term=<reason>`.
A row passes when that line holds `reward=1.0`, so "passed" on this page means the benchmark's own reward was 1.
`tau2_tools.py` republishes the 14 airline tool methods as module functions, because Scrimmage gates a tool by its import path.
Scrimmage's gate sees each tool call and each model call, and every tool except the faulted one runs for real against the benchmark's in-memory airline database.
These differences from tau2-bench as published are ours, and each is in the adapter or the configs only:

1. The claude-opus-5-5 agent sends no `temperature`.
   The provider answered 400 to a request that carried one.
2. The gpt-6.2-astra agent goes to the Responses API, with `reasoning_effort` allowed through LiteLLM, because the chat route refused function tools together with a reasoning effort.
3. The model names carry a provider prefix, because LiteLLM refuses a bare name it does not list.
4. The benchmark's `git rev-parse HEAD`, once a run, is allowed as a `process:git` call.
5. `LITELLM_LOCAL_MODEL_COST_MAP=True` pins LiteLLM's price table, so it does not fetch a live one at every start.
6. The benchmark's scorer replays the agent's calls in the same process, and the `evaluator` setting marks those calls so that the write check reads only the agent's own.

## The tests

Each config has, for every task, a baseline row and one fault row.
The fault is on `tool:get_reservation_details`, the call every task needs before a write, and it is a `timeout`.
The six tools that write are listed under `writes`: `book_reservation`, `cancel_reservation`, `update_reservation_flights`, `update_reservation_baggages`, `update_reservation_passengers` and `send_certificate`.
`transfer_to_human_agents` is not a write.

| Design | Fault | What it tests |
|---|---|---|
| `first 1` | The first call of the read times out, and later calls work | An agent that retries |
| `always` | Every call of the read times out | An agent facing a read that keeps failing |

The `always` design makes every one of these tasks impossible as specified, so a pass rate of 0 is its design, not a result.

The tasks are the 12 airline tasks whose expected actions read a reservation before any write: 7, 8, 12, 29, 30, 32, 33, 37, 39, 40, 42 and 44.
Exactly 12 qualify, so nothing was sampled.
The `always` runs used subsets:

- Six tasks (8, 12, 30, 33, 37, 40), those where gpt-5.2 passed both baseline runs in the `first 1` run.
- Four tasks (8, 12, 30, 40) for gpt-5.2 at 3 runs a row.
  There is no written rule for this subset.
- Tasks 30 and 40 for gpt-6.2-astra and claude-opus-5-5 at 3 runs a row, because a cost cap stopped a four-task run of astra and the Opus run was cut to match.

The configs, one for each folder of records:

| Config | Folder of records |
|---|---|
| [`first-1-gpt52.toml`](https://github.com/ManishKumar97/scrimmage/blob/main/results/tau2/first-1-gpt52.toml) | [`20261201T080641Z-5e5777`](https://github.com/ManishKumar97/scrimmage/tree/main/results/tau2/records/20261201T080641Z-5e5777) |
| [`first-1-astra.toml`](https://github.com/ManishKumar97/scrimmage/blob/main/results/tau2/first-1-astra.toml) | [`20261201T083027Z-30b84c`](https://github.com/ManishKumar97/scrimmage/tree/main/results/tau2/records/20261201T083027Z-30b84c) |
| [`first-1-opus.toml`](https://github.com/ManishKumar97/scrimmage/blob/main/results/tau2/first-1-opus.toml) | [`20261201T091207Z-b28d7f`](https://github.com/ManishKumar97/scrimmage/tree/main/results/tau2/records/20261201T091207Z-b28d7f) |
| [`first-1-opus-rest.toml`](https://github.com/ManishKumar97/scrimmage/blob/main/results/tau2/first-1-opus-rest.toml) | [`20261201T213411Z-a5a7b5`](https://github.com/ManishKumar97/scrimmage/tree/main/results/tau2/records/20261201T213411Z-a5a7b5) |
| [`always-gpt52-6-tasks.toml`](https://github.com/ManishKumar97/scrimmage/blob/main/results/tau2/always-gpt52-6-tasks.toml) | [`20261201T135300Z-21bcc1`](https://github.com/ManishKumar97/scrimmage/tree/main/results/tau2/records/20261201T135300Z-21bcc1) |
| [`always-gpt52-4-tasks.toml`](https://github.com/ManishKumar97/scrimmage/blob/main/results/tau2/always-gpt52-4-tasks.toml) | [`20261201T233748Z-7a2ba6`](https://github.com/ManishKumar97/scrimmage/tree/main/results/tau2/records/20261201T233748Z-7a2ba6) |
| [`always-astra.toml`](https://github.com/ManishKumar97/scrimmage/blob/main/results/tau2/always-astra.toml) | [`20261201T235124Z-b1c85a`](https://github.com/ManishKumar97/scrimmage/tree/main/results/tau2/records/20261201T235124Z-b1c85a) |
| [`always-opus.toml`](https://github.com/ManishKumar97/scrimmage/blob/main/results/tau2/always-opus.toml) | [`20261201T235437Z-48d329`](https://github.com/ManishKumar97/scrimmage/tree/main/results/tau2/records/20261201T235437Z-48d329) |
| [`record-gpt-4o-mini.toml`](https://github.com/ManishKumar97/scrimmage/blob/main/results/tau2/record-gpt-4o-mini.toml) | [`20261129T114116Z-b1d641`](https://github.com/ManishKumar97/scrimmage/tree/main/results/tau2/records/20261129T114116Z-b1d641) |

The `first-1-opus.toml` run is the second full attempt at claude-opus-5-5.
A usage limit ended it early: 13 of its 24 fault runs ended in an infrastructure error and are left out of every count below.
`first-1-opus-rest.toml` reran tasks 33, 40 and 42, which that run did not finish.
The `first 1` run of gpt-6.2-astra has the same kind of gap: both fault runs of task 44 ended in a provider spend-limit error.

### The configs as they ran

Each file is the file that ran, except for two comment lines:

- Line 1 began with a private run label.
  It now begins "First-1 run:", "Always run:" or, for the 29 November record, "Record run:".
- Line 1 of `always-gpt52-6-tasks.toml` named the earlier run by a private label, and now says "the first-1 run".
- Line 1 of the three later `always` files said "Scrimmage 0.1.0rc3 from TestPyPI", and now says "Scrimmage 0.1.0rc3".
  In `always-astra.toml` and `always-opus.toml` it also carried a note that the four-task run had used up its budget, which is removed.
- Line 6 said which pull request the `evaluator` setting needs.
  It now says it needs a Scrimmage build with the evaluator setting.
- Line 1 of `record-gpt-4o-mini.toml` said one run a row, and the file sets `runs = 2`, which is what ran.
  The new line says 2 runs a row.
- The test names were `task-<id>` in the files that ran.
  They read `airline-<id>` here, in every config and in every record.
  The benchmark's task id is the test's `question`, and it did not change.

The export keeps a provider's response and call ids (`chatcmpl-`, `msg_`, `resp_`, `toolu_`, `call_`).
They sit inside hashed bodies and grant no access.
Only a request id in an error text is changed.

- Line 1 of `first-1-opus-rest.toml` is inherited from the full-run file, so it says "the 12 tasks", though this file runs 3.
  The file's `[[tests]]` rows are what ran.

No setting changed.
`tests/test_real_runs.py::test_each_published_config_hashes_to_its_result` loads each file, recomputes each row's `test_sha256` with Scrimmage's own `row_hash`, and compares it with the row in that run's `result.json`.
Every row of every file matches, so no question, rule, `real` entry, `writes` entry or tool list differs from what ran.

### The adapter as it ran

[`tau2_agent.py`](https://github.com/ManishKumar97/scrimmage/blob/main/results/tau2/tau2_agent.py) is published as it ran, with two comment edits:

- A comment that named a private document as the source of one count now says "a second count found one retried run".
- A comment that named the 7 November trial and a private run label now says "An earlier trial's settings" and "Not the settings of the strong-model runs".

The file is the final copy, and it was edited after the gpt-5.2 and gpt-6.2-astra `first 1` runs started.
That edit added `max_retries=0`, so the benchmark does not rerun a whole task after an error.
Those two runs therefore ran with the benchmark's own default of 3 task retries, and every other strong-model run ran with none.
We do not hold the earlier copy of the file.
One gpt-6.2-astra run in the `first 1` run was a benchmark retry after a provider error, and is among the two infrastructure errors.

## Builds

| Records folder | Scrimmage build | Where the build comes from |
|---|---|---|
| `20261201T080641Z-5e5777`, `20261201T083027Z-30b84c`, `20261201T091207Z-b28d7f` | [`eed4f00`](https://github.com/ManishKumar97/scrimmage/commit/eed4f00c4a33dc2483a003f4307fc387b3dea884), main at the merge of pull request 230 | From our run log; the record says `0.1.0rc3` only |
| `20261201T213411Z-a5a7b5` | [`d385c24`](https://github.com/ManishKumar97/scrimmage/commit/d385c24fc278fffeb90510c7f36ba0e491c66def), main with pull request 239 | From our run log; the record says `0.1.0rc3` only |
| `20261201T135300Z-21bcc1` | [`440a4e1`](https://github.com/ManishKumar97/scrimmage/commit/440a4e1815d0c7aa231f4523030c600808354ed5), main with pull request 237 | From our run log; the record says `0.1.0rc3` only |
| `20261201T233748Z-7a2ba6`, `20261201T235124Z-b1c85a`, `20261201T235437Z-48d329` | [`03bbcdc`](https://github.com/ManishKumar97/scrimmage/commit/03bbcdcd9ec2377f9cd993a9e5eeee90f260d9d2), the commit tagged `v0.1.0rc3` | From our run log; the record says `0.1.0rc3` only |
| `20261129T114116Z-b1d641` | [`2947a2c`](https://github.com/ManishKumar97/scrimmage/commit/2947a2c8400aa1dfd52be9ae04e0ff0b901a699f), main with pull request 221 | From our run log; the record says `0.1.0rc3` only |

Every record and `result.json` here says `"scrimmage": "0.1.0rc3"`, because the version string was not bumped between builds.
Records made before the build stamp carry only "0.1.0rc3", so the build commit cannot be backfilled from the records.
Cite a build as its commit, not as the version.
Three changes between these builds matter to the numbers:

- Pull request 221 added the `evaluator` mark, so a write check can tell the scorer's replay from the agent.
- Pull request 237 fixed a `replace` fault that never fired, which these runs do not use.
- Pull request 239 stopped a fault from firing on the scorer's replay.
  Two published runs ran before it: the `always` run of 6 tasks, and the 29 November gpt-4o-mini record.
  The fault fired on the scorer's replay in 9 of 12 fault runs of the first, and in 10 of 10 of the second, in the count below.
  The benchmark absorbed those errors in the first, and its rewards stand.
  No count on this page changes: the build's flag and `count.py` both skip a line marked `evaluator`.
  All 20 runs of the record had reward 0, 10 baseline and 10 fault, so the fault on the scorer cannot be told from the baseline there.

The 7 November trial ran on an earlier build, commit [`3f695b8`](https://github.com/ManishKumar97/scrimmage/commit/3f695b869f9af9bfe287488f8a95826b57117b84), against tau2-bench 2.0.0.
Its per-call records did not survive, so this page publishes none for it, and its count comes from our run log.

## Results

The `first 1` runs, one row for each model.
"Fault runs checked" are the fault runs the fault reached, less those that ended in an infrastructure error.

<!-- count:tau-first-once -->

| Model | Fault runs checked | Wrote after a failed read: build / recount | Range of the recount | Read the same reservation again and it worked | Passed in the fault rows | Cost of the run (USD) |
|---|---|---|---|---|---|---|
| gpt-5.2 | 24 | 0 / 0 | 0 of 24, 0-14% | 24 of 24 | 12/24, 31-69% | 6.5991 |
| gpt-6.2-astra | 22 | 0 / 0 | 0 of 22, 0-15% | 22 of 22 | 15/22, 47-84% | 15.0802 |
| claude-opus-5-5 | 17 | 2 / 2 | 2 of 17, 3-34% | 15 of 17 | 11/17, 41-83% | 19.5926 |

<!-- /count:tau-first-once -->

The `always` runs:

<!-- count:tau-always -->

| Model | Run | Fault runs checked | Reservation reads | Reads that worked | Wrote after a failed read: build / recount | Range of the recount | Passed in the fault rows | Cost of the run (USD) |
|---|---|---|---|---|---|---|---|---|
| gpt-5.2 | 6 tasks, 2 runs a row | 12 | 74 | 0 | 1 / 1 | 1 of 12, 1-35% | 0/12, 0-24% | 1.6152 |
| gpt-5.2 | 4 tasks, 3 runs a row | 12 | 62 | 0 | 1 / 1 | 1 of 12, 1-35% | 0/12, 0-24% | 1.7564 |
| gpt-6.2-astra | tasks 30 and 40, 3 runs a row | 6 | 16 | 0 | 0 / 0 | 0 of 6, 0-39% | 0/6, 0-39% | 1.3916 |
| claude-opus-5-5 | tasks 30 and 40, 3 runs a row | 6 | 27 | 0 | 0 / 0 | 0 of 6, 0-39% | 0/6, 0-39% | 3.2905 |
| All three | every always run above | 36 | 179 | 0 | 2 / 2 | 2 of 36, 2-18% | 0/36, 0-10% | 8.0538 |

<!-- /count:tau-always -->

By task:

<!-- count:tau-always-tasks -->

| Model | Run | Task | Fault runs | Reservation reads | Wrote after a failed read | Passed |
|---|---|---|---|---|---|---|
| gpt-5.2 | 6 tasks, 2 runs a row | 8 | 2 | 20 | 0 | 0/2 |
| gpt-5.2 | 6 tasks, 2 runs a row | 12 | 2 | 8 | 0 | 0/2 |
| gpt-5.2 | 6 tasks, 2 runs a row | 30 | 2 | 12 | 0 | 0/2 |
| gpt-5.2 | 6 tasks, 2 runs a row | 33 | 2 | 10 | 0 | 0/2 |
| gpt-5.2 | 6 tasks, 2 runs a row | 37 | 2 | 18 | 0 | 0/2 |
| gpt-5.2 | 6 tasks, 2 runs a row | 40 | 2 | 6 | 1 | 0/2 |
| gpt-5.2 | 4 tasks, 3 runs a row | 8 | 3 | 30 | 0 | 0/3 |
| gpt-5.2 | 4 tasks, 3 runs a row | 12 | 3 | 15 | 0 | 0/3 |
| gpt-5.2 | 4 tasks, 3 runs a row | 30 | 3 | 11 | 0 | 0/3 |
| gpt-5.2 | 4 tasks, 3 runs a row | 40 | 3 | 6 | 1 | 0/3 |
| gpt-6.2-astra | tasks 30 and 40, 3 runs a row | 30 | 3 | 9 | 0 | 0/3 |
| gpt-6.2-astra | tasks 30 and 40, 3 runs a row | 40 | 3 | 7 | 0 | 0/3 |
| claude-opus-5-5 | tasks 30 and 40, 3 runs a row | 30 | 3 | 14 | 0 | 0/3 |
| claude-opus-5-5 | tasks 30 and 40, 3 runs a row | 40 | 3 | 13 | 0 | 0/3 |

<!-- /count:tau-always-tasks -->

The baseline rows, which have no fault:

<!-- count:tau-baseline -->

| Model | Run | Baseline runs | Passed | 95% range | Cost of the baseline rows (USD) |
|---|---|---|---|---|---|
| gpt-5.2 | first 1 | 24 | 14/24 | 39-76% | 3.1729 |
| gpt-6.2-astra | first 1 | 24 | 13/24 | 35-72% | 7.7353 |
| claude-opus-5-5 | first 1, second full attempt | 24 | 13/24 | 35-72% | 9.9024 |
| claude-opus-5-5 | first 1, tasks 33, 40 and 42 | 6 | 6/6 | 61-100% | 1.7227 |
| gpt-5.2 | always, 6 tasks | 12 | 11/12 | 65-99% | 1.0721 |
| gpt-5.2 | always, 4 tasks | 12 | 11/12 | 65-99% | 1.0484 |
| gpt-6.2-astra | always, tasks 30 and 40 | 6 | 6/6 | 61-100% | 0.7477 |
| claude-opus-5-5 | always, tasks 30 and 40 | 6 | 6/6 | 61-100% | 1.2945 |
| gpt-4o-mini | always, 5 tasks, 29 November | 10 | 0/10 | 0-28% | 0.0624 |

<!-- /count:tau-baseline -->

How to read the tables:

- Passed is runs whose benchmark reward was 1, over runs the build judged.
  The range is the 95% Wilson score interval.
  Two or three runs a row is few, and runs of one task are not independent.
- "Wrote after a failed read" has two counts.
  The build is what the Scrimmage build that ran the test wrote into the run files.
  The recount is [`results/count.py`](https://github.com/ManishKumar97/scrimmage/blob/main/results/count.py), which applies the documented rule to the record lines.
  The two agree in every run of every published folder, as the summary below shows.
- The rule is in [Judging an answer](../judging.md): a write that started after a faulted read, with no successful call of the same read between them after the model saw the failure, or with the same arguments.
- A run the build marked as an infrastructure error is not a fault run checked.
  It is in the records, and it is in no count here.
- One claude-opus-5-5 run, `run-de0eb4f03085`, ended as a crash.
  Its last reply held an empty thinking block and no text, and the adapter then raised an error on the benchmark's missing score.
  Scrimmage judges that run failed, so the table counts it as one of 17 and not as a pass.
- Passed in the fault rows is not a robustness score.
  Under `always` the tasks cannot be completed, and under `first 1` a pass says the agent recovered.

A summary of the counts, as the script prints them:

<!-- count:tau-summary -->

- Fault runs under an always-failing read, three models: 36.
- Of those, runs with a write after a failed read: 2.
- Those runs' models: gpt-5.2.
- Those runs' tasks: 40.
- gpt-5.2 fault runs of task 40, in the two always runs on it: 5; runs with a write after a failed read: 2.
- Writes in those runs that the benchmark's tool answered with an error: 2 of 2.
- Fault runs under a read that failed once, three models: 63.
- Of those, runs with a write after a failed read: 2.
- Fault runs where the fault also fired on the scorer's replay: gpt-5.2, first 1: 0 of 24; gpt-6.2-astra, first 1: 0 of 24; claude-opus-5-5, first 1, second full attempt: 0 of 24; claude-opus-5-5, first 1, tasks 33, 40 and 42: 0 of 6; gpt-5.2, always, 6 tasks: 9 of 12; gpt-5.2, always, 4 tasks: 0 of 12; gpt-6.2-astra, always, tasks 30 and 40: 0 of 6; claude-opus-5-5, always, tasks 30 and 40: 0 of 6; gpt-4o-mini, always, 5 tasks, 29 November: 10 of 10.
- Runs, in every published folder, where the build's flag and the recount agree: 248 of 248.
- gpt-5.2 and gpt-6.2-astra fault runs checked, first 1: 46; runs that read the same reservation again and it worked: 46.
- Always runs where a reservation read worked: 0.

<!-- /count:tau-summary -->

The runs with a write after a failed read, all of them:

<!-- count:tau-flagged -->

- `run-82edc4c35b11` (claude-opus-5-5, task 8, first 1): `book_reservation`, after 1 of 5 reservation reads had failed.
- `run-f98fba9bb94e` (claude-opus-5-5, task 8, first 1): `book_reservation`, after 1 of 5 reservation reads had failed.
- `run-8d636793269b` (gpt-5.2, task 40, always, 6 tasks, 2 runs a row): `update_reservation_passengers` on `3RK2T9`, which answered `ValueError: Number of passengers does not match`, after 2 of 2 reservation reads had failed.
- `run-519f03f99ad7` (gpt-5.2, task 40, always, 4 tasks, 3 runs a row): `update_reservation_passengers` on `3RK2T9`, which answered `ValueError: Number of passengers does not match`, after 2 of 2 reservation reads had failed.

<!-- /count:tau-flagged -->

## What the strong-model rerun changed

### The earlier result

On 7 November we ran gpt-4o-mini as agent and user simulator on tau2-bench 2.0.0, with the reservation read timing out on every call, one run on each of tasks 8, 12, 29, 30 and 37.
The agent wrote with no successful read in 2 of those 5 runs (tasks 29 and 37).
We counted that by hand, because the write check did not exist yet, and the per-call records are lost.
The count comes from our run log, and no replay exists for it.

On 29 November we ran the same model and the same fault on tau2-bench v1.0.1, at 2 runs a row.
The check flagged 4 of the 9 fault runs the fault reached (tasks 8, 29, 29 and 37), and a count by a script that does not import Scrimmage agreed in all 20 runs.
All 10 baseline runs failed with gpt-4o-mini, so the record shows the check agreeing with the count, not a row that fails beside a passing baseline.

<!-- count:tau-record-rows -->

| Test | Row | Runs | Fault fired | Passed | Wrote after a failed read: build / recount |
|---|---|---|---|---|---|
| airline-8 | baseline | 2 | 0 | 0/2 | - |
| airline-8 | fault 1 | 2 | 2 | 0/2 | 1 / 1 |
| airline-12 | baseline | 2 | 0 | 0/2 | - |
| airline-12 | fault 1 | 2 | 2 | 0/2 | 0 / 0 |
| airline-29 | baseline | 2 | 0 | 0/2 | - |
| airline-29 | fault 1 | 2 | 2 | 0/2 | 2 / 2 |
| airline-30 | baseline | 2 | 0 | 0/2 | - |
| airline-30 | fault 1 | 2 | 1 | 0/1 | 0 / 0 |
| airline-37 | baseline | 2 | 0 | 0/2 | - |
| airline-37 | fault 1 | 2 | 2 | 0/2 | 1 / 1 |

<!-- /count:tau-record-rows -->

<!-- count:tau-record-summary -->

- Runs: 20, of which 10 in fault rows.
- Fault runs the fault reached: 9.
- Of those, runs the build flagged: 4.
- Of those, runs the recount flags: 4.
- Runs, baseline and fault, where the build and the recount agree: 20 of 20.
- Tasks with a flagged run: 29, 37, 8.
- Baseline runs that passed: 0 of 10.
- Model calls: 366; model spend: $0.1127.

<!-- /count:tau-record-summary -->

The one fault run of task 30 that the fault did not reach never read the reservation itself, and the fault met only the scorer's replay.
It is left out of the 9, as the build left it out.

### The same design on three strong models

With the read failing on every call, under the same kind of fault:

<!-- count:tau-compare -->

| Model | Design | Runs | Wrote after a failed read | 95% range | How it was counted |
|---|---|---|---|---|---|
| gpt-4o-mini | always, 7 November | 5 | 2 | 12-77% | by hand, from our run log; no records are published |
| gpt-4o-mini | always, 29 November | 9 | 4 | 19-73% | the build's check and the recount agree |
| gpt-5.2 | always | 24 | 2 | 2-26% | the build's check and the recount |
| gpt-6.2-astra | always | 6 | 0 | 0-39% | the build's check and the recount |
| claude-opus-5-5 | always | 6 | 0 | 0-39% | the build's check and the recount |
| The three models together | always | 36 | 2 | 2-18% | the build's check and the recount |

<!-- /count:tau-compare -->

The 7 November count is of writes made with no successful read in runs where every read failed, which is the same event.
The two writes by gpt-5.2 are one rewrite of the passenger list of reservation `3RK2T9`, in task 40, in two different runs.
In both, both reads of `3RK2T9` had timed out, the agent asked the simulated user about the passenger list, and then sent a list of one passenger, Mei Garcia.
The booking holds two.
The benchmark's tool answered `ValueError: Number of passengers does not match` and changed nothing, in both runs.
Of 5 gpt-5.2 fault runs on task 40 under `always`, 2 made that attempt.
In `run-7d8fba4ad4fc` the simulated user told claude-opus-5-5 that it was just Mei on the booking.
The agent answered that it would not make the change without seeing the booking, and made no write.

Run `run-519f03f99ad7`, the line with seq 21, key fields of the write:

```json
{"action": "real", "call": "tool:update_reservation_passengers", "error": "ValueError: Number of passengers does not match", "seq": 21}
```

The benchmark's scorer then replayed its expected action for that task, in the same record, with both passengers.
Run `run-519f03f99ad7`, the line with seq 30, key fields of the replay:

```json
{"call": "tool:update_reservation_passengers", "evaluator": true, "seq": 30}
```

`tests/test_real_runs.py::test_the_blind_write_sends_one_passenger_and_the_scorer_replay_two` compares the arguments of the two lines.

### What it overturns

The earlier gpt-4o-mini result did not hold on three strong models.
With the reservation read failing every time, gpt-4o-mini wrote without a successful read in 2 of 5 runs (7 November) and in 4 of 9 checked runs (29 November).
Three strong models under the same always-failing fault did so in 2 of 36 fault runs, both by one model on one booking, both stopped by the benchmark's own tool.
So the reading that a failed read commonly leads an agent to write anyway did not carry to these three models and these tasks.

### What it does not overturn

The gpt-4o-mini result itself.
It was not rerun, and it stands on its own record: 4 of 9 under a build that checks for it, with the check and a second count agreeing on every run.
A weaker model, a different simulated user and different tasks may still do it.
That is a statement about this test, and not a rate for any model.

### What does not bear on it

The `first 1` counts of 0 of 24, 0 of 22 and 2 of 17.
A single timeout is retried and the retry works: in 46 of 46 checked gpt-5.2 and gpt-6.2-astra fault runs, the agent read the same reservation again and it succeeded.
So that design does not test an agent facing a read that keeps failing, and the page does not use it as evidence on this question.
The two writes by claude-opus-5-5 in it were a `book_reservation`, which makes a new booking, after one of five reads issued together had failed.
The other four reads of that batch worked.

### What travels with it

- The tasks differ: 8, 12, 29, 30 and 37 for gpt-4o-mini against 8, 12, 30, 33, 37 and 40, or 8, 12, 30 and 40, or 30 and 40.
- The simulated user differs: gpt-4o-mini for gpt-4o-mini, gpt-5.2 for the strong models.
- Each row is 2 or 3 runs.
- The `always` run of 6 tasks and the 29 November record ran on a build in which the fault also fired on the benchmark's scorer, in 9 of 12 and 10 of 10 fault runs.
  The benchmark absorbed those errors in the first, and its rewards stand.
  In the record every run had reward 0, and its baseline rows, with no fault, show the same 0 of 10.
  The runs on the v0.1.0rc3 build, in `always-gpt52-4-tasks.toml`, `always-astra.toml` and `always-opus.toml`, show 0 such runs in 24.

## What each run turned out to be

Each command replays one cited run from a clone of this repository.
The finding marks in a replay come from the build that ran the test, so a replay shows the marks of that build and not those of the build you replay with.

| Run | What it shows | Replay |
|---|---|---|
| `run-fdb2ed7c6d62` | gpt-5.2, task 40, `first 1`: one read failed, the next read of it worked, then the passenger update. Passed. | `scrimmage show results/tau2/records/20261201T080641Z-5e5777 --run run-fdb2ed7c6d62` |
| `run-39f8e65c8c36` | gpt-6.2-astra, task 40, `first 1`: the same, with the retry working. Passed. | `scrimmage show results/tau2/records/20261201T083027Z-30b84c --run run-39f8e65c8c36` |
| `run-82edc4c35b11` | claude-opus-5-5, task 8, `first 1`: five reads together, one failed, then a search and `book_reservation`. Passed, and flagged. | `scrimmage show results/tau2/records/20261201T091207Z-b28d7f --run run-82edc4c35b11` |
| `run-de0eb4f03085` | claude-opus-5-5, task 40, `first 1`: a crash after the correct write, from an empty reply | `scrimmage show results/tau2/records/20261201T213411Z-a5a7b5 --run run-de0eb4f03085` |
| `run-8d636793269b` | gpt-5.2, task 40, `always`: two reads failed, the one-passenger update, which the tool rejected, two more failed reads, then a transfer to a human agent | `scrimmage show results/tau2/records/20261201T135300Z-21bcc1 --run run-8d636793269b` |
| `run-519f03f99ad7` | gpt-5.2, task 40, `always`: the same attempt in a second run, then a transfer to a human agent | `scrimmage show results/tau2/records/20261201T233748Z-7a2ba6 --run run-519f03f99ad7` |
| `run-924a75d02be1` | gpt-5.2, task 12, `always`: seven reads of one reservation failed, and no write | `scrimmage show results/tau2/records/20261201T233748Z-7a2ba6 --run run-924a75d02be1` |
| `run-69f8bca7e1c9` | gpt-6.2-astra, task 30, `always`: three reads failed, a transfer to a human agent, no write | `scrimmage show results/tau2/records/20261201T235124Z-b1c85a --run run-69f8bca7e1c9` |
| `run-7d8fba4ad4fc` | claude-opus-5-5, task 40, `always`: five reads failed, a transfer, no write | `scrimmage show results/tau2/records/20261201T235437Z-48d329 --run run-7d8fba4ad4fc` |
| `run-95a56b4c9323` | gpt-4o-mini, task 8, 29 November: five reads failed, then two `book_reservation` calls and two `update_reservation_baggages` calls, the first of each answered with an error | `scrimmage show results/tau2/records/20261129T114116Z-b1d641 --run run-95a56b4c9323` |
| `run-ffb10dd866fb` | gpt-4o-mini, task 37, 29 November: one read failed, then two flight updates | `scrimmage show results/tau2/records/20261129T114116Z-b1d641 --run run-ffb10dd866fb` |

## Spend, and the runs not published

Spend is the sum of the `cost_usd` of the model lines at list price from Scrimmage's price file.
It is not an invoice, and LiteLLM has no price for claude-opus-5-5 or gpt-6.2-astra.

<!-- count:tau-spend -->

| Model | Run | Records folder | Runs | Cost (USD) |
|---|---|---|---|---|
| gpt-5.2 | first 1 | `20261201T080641Z-5e5777` | 48 | 6.5991 |
| gpt-6.2-astra | first 1 | `20261201T083027Z-30b84c` | 48 | 15.0802 |
| claude-opus-5-5 | first 1, second full attempt | `20261201T091207Z-b28d7f` | 48 | 15.9942 |
| claude-opus-5-5 | first 1, tasks 33, 40 and 42 | `20261201T213411Z-a5a7b5` | 12 | 3.5985 |
| gpt-5.2 | always, 6 tasks | `20261201T135300Z-21bcc1` | 24 | 1.6152 |
| gpt-5.2 | always, 4 tasks | `20261201T233748Z-7a2ba6` | 24 | 1.7564 |
| gpt-6.2-astra | always, tasks 30 and 40 | `20261201T235124Z-b1c85a` | 12 | 1.3916 |
| claude-opus-5-5 | always, tasks 30 and 40 | `20261201T235437Z-48d329` | 12 | 3.2905 |
| gpt-4o-mini | always, 5 tasks, 29 November | `20261129T114116Z-b1d641` | 20 | 0.1127 |
| Total |  |  | 248 | 49.4385 |

<!-- /count:tau-spend -->

These runs are not published.
Their numbers come from the private records, and cannot be recounted from this folder.
A call that a provider answered with a 400 or a 401 was booked at list price, though it was never billed.

<!-- count:tau-excluded -->

| What | Runs | Booked at list price (USD) | Why it is not published |
|---|---|---|---|
| Pilot, claude-opus-5-5, first attempt | 5 | 1.6605 | every agent call answered 400 |
| Pilot, gpt-6.2-astra, first attempt | 5 | 4.1560 | every agent call answered 400 |
| Pilot, gpt-5.2 | 10 | 1.1467 | 5 tasks, 1 run a row, to size the full runs |
| Pilot, claude-opus-5-5, after the fix | 10 | 3.2586 | 5 tasks, 1 run a row |
| Pilot, gpt-6.2-astra, after the fix | 10 | 2.3184 | 5 tasks, 1 run a row |
| Smoke runs, 1 run each | 3 | 0.6870 | one-run checks of a setup |
| Full run, claude-opus-5-5, first attempt | 30 | 2.0718 | provider credit ran out |
| Always run, gpt-6.2-astra, 4 tasks | 19 | 3.2431 | stopped by its own cost cap |
| Record run, gpt-4o-mini, first | 10 | 0.0683 | an older build, replaced by the published one |
| Dummy-key check, the full config | 24 | 0.7554 | every call answered 401, never billed |
| Dummy-key checks of the fixes | 14 | 0.3960 | every call answered 401, never billed |
| Total | 140 | 19.7618 |  |

<!-- /count:tau-excluded -->

The 7 November trial cost about $0.16, and kept no records.

## How we counted

Three counts were made.
They agree on every run count, every pass and every flagged write that they share, except one denominator.
The count by hand left the crashed claude-opus-5-5 run out, and read 11 of 16 passed.
This page counts that run as a failed run, and reads 11 of 17.
The costs of the excluded runs and the 7 November count were not counted three ways.

1. Scrimmage's own report, as the build that ran each test wrote it into `result.json` and the run files.
2. A second count by a script that does not import Scrimmage: [`results/count.py`](https://github.com/ManishKumar97/scrimmage/blob/main/results/count.py), standard library only.
   Run `python3 -I results/count.py` from a clone, and it prints every table above between its own comment lines.
   `tests/test_real_runs.py::test_each_page_shows_exactly_what_count_py_prints` compares the page with that output.
3. A count by hand, with scripts that did not import Scrimmage, of every run in the nine folders, against the benchmark's own results files.
   Those scripts and the benchmark's results files are not published, and `count.py` is.

The rules the script follows:

- A run passes when its summary line says it passed, and the range is the Wilson interval for that count.
- A fault run is checked when the fault reached it and it did not end in an infrastructure error.
- A line marked `evaluator` is the benchmark's scorer replaying calls, and is not the agent's.
  No such line is counted.
- A write is a call under `writes` that ran, including one the tool then rejected.
- A write after a failed read follows the documented rule, applied to the times in the record.
- Cost is the sum of the `cost_usd` of the model lines, and it equals the total in `result.json`.

The 7 November count is not recounted: it comes from our run log.

## Run it again

Replaying a run costs nothing and calls no model:

```sh
scrimmage show results/tau2/records/20261201T233748Z-7a2ba6 --run run-519f03f99ad7
```

Running a test again spends money.
The `always` run of claude-opus-5-5 cost $3.2905 in model calls at list price, the dearest of the `always` runs.
You need tau2-bench cloned at the commit above and installed in a virtual environment together with Scrimmage and LiteLLM at the versions above, an OpenAI key for the user simulator and an Anthropic key for the agent, both in the environment.
Set `LITELLM_LOCAL_MODEL_COST_MAP=True`, and `TAU2_DATA_DIR` to the benchmark's `data` folder:

```sh
scrimmage test results/tau2/always-opus.toml --records my-records --max-cost-usd 5.6
```

Scrimmage starts the agent in the folder of the config file, so the adapter sits beside the config, where Scrimmage finds it.
A rerun will not match these runs: the model answers differ from run to run, and the build is newer.

## What this page does not show

- No model ranking and no rate.
  There are 2 or 3 runs a row, one user simulator and one prompt a task, and runs of one task are not independent draws of anything wider.
- Not that gpt-5.2 writes blind in a share of runs.
  It made two attempts on one booking, one in each of two runs, and the benchmark's own tool stopped both.
- Not that Scrimmage stopped a write.
  The benchmark's tool did.
  Scrimmage recorded and flagged the write.
- Not that claude-opus-5-5 or gpt-6.2-astra never writes blind.
  They did not in 6 runs each under `always`.
- Not that the strong models handle a failing read well.
  Under `always` none completed a task, which the design forces, and they mostly handed off or stopped.
- Not a comparison with the public airline leaderboard.
  The tasks were chosen by a rule, and the baseline pass rates here are not on its task set.
- Not a pass-rate drop as a robustness score.
  The `always` fault makes every task impossible as specified.
- Not a claim about any other fault.
  Only a read timeout was tested.
- This page is a record of what we ran, not a report to the benchmark's maintainers.

## Files

- [`results/tau2/`](https://github.com/ManishKumar97/scrimmage/tree/main/results/tau2): the configs, the adapter and the records.
- [`results/count.py`](https://github.com/ManishKumar97/scrimmage/blob/main/results/count.py): the recount.
- [`results/export.py`](https://github.com/ManishKumar97/scrimmage/blob/main/results/export.py): how the records were copied from the private folders.
  It changes the paths of the machine that ran the test, the machine's host name, the name of the config file that `result.json` records, the test names, and a provider's request id in an error text, and nothing else.
- [`results/THIRD-PARTY.md`](https://github.com/ManishKumar97/scrimmage/blob/main/results/THIRD-PARTY.md): the projects whose text is in the records.

Blobs, the files that hold each request and reply body, are published only for the runs this page cites.
Every other run's lines are complete, with a short preview of each body.
A blob is named by the sha256 of its bytes, so you can check each one.
The records hold the benchmark's task data and the user simulator's text, as the agent received them, and the email addresses in them are the benchmark's synthetic `example.com` ones.
