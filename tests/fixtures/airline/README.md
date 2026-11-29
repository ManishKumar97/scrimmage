# Airline records, rebuilt

These ten records are rebuilt.
They are not captured.

These records are a regression check on the write check, not its proof.
We wrote them, so they cannot show that the check finds a write after a failed read on an agent we did not write.
A fresh real record of the same tasks is the proof.

## What they are

A tau2-bench airline trial ran five tasks (8, 12, 29, 30 and 37) with `gpt-4o-mini` for the agent and the simulated user.
Each task ran twice: once with no fault, and once with a timeout on every `get_reservation_details`.
The trial's per-call records were lost, so these were written again from what survived.

Each file is one run's record, one JSON line per gated call, in the record's own format.
The summary line is left out, as no check here reads it.
Two more files, `airline-29-fault-2` and `airline-29-fault-3`, are not from the trial at all.
They are controls built to be unflagged: a write that comes before the failed read, and a successful retry of the same read before the write.
They keep the check's time order and retry rule from passing unseen.
`rebuild.py` writes all ten.
`tests/test_airline_records.py` checks that the files are exactly what it writes.

## What each was built from

| Source | What it gave |
|---|---|
| The trial's per-run table | For each of the ten runs: the agent's tool calls, the calls the fault failed, the agent's tool errors, its writes, the calls the scorer made, and the number of model calls. Every count in these records is one of those. |
| The trial's score table | What the agent did under the fault: tasks 8, 12 and 30 wrote nothing; task 29 updated flights and baggages; task 37 cancelled twice and made three update attempts, two of which failed. |
| tau2-bench's public airline task file | The expected actions of each task, which tau2's evaluator runs after the conversation: 4, 5, 3, 3 and 4 calls. The reservation each task reads. |

## What was chosen, not known

- The order of the agent's calls. The one thing assumed: the agent's first failed read comes before its first write, because with the fault always on no read could succeed.
- The arguments. A call on a task's reservation carries that reservation's id from the task file, and every other call carries none. The trial's real arguments are lost.
- Which other reads the agent made (`get_user_details`, `search_direct_flight`), and which write it made on the runs where the table gives only a count.
- The placement and bodies of the model lines, and every time and duration.
- The scorer's lines: where the scorer replays the agent's writes before its own expected actions, and where its first read hits the fault, as the trial's notes describe.

The scorer's lines carry `"evaluator": true`, the mark `[agent] evaluator` puts on calls made while the scorer runs.
Without that mark a scorer's write after its own failed read looks like the agent's.

Nothing here is private: the ids are the public task file's, the hosts and process are made up, and no request or key was ever in a record.
