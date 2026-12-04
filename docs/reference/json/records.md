# JSON output: records and values

Within `record.v1`, a field is only added, never renamed, removed or given another meaning; see [Schemas](../../schemas.md).
A reader ignores a field it does not know.

## A service run's summary line

The last line of a run's record, in the records folder, is its summary.
A run of an agent [inside a web service](../../agents/service.md) carries three more fields in it.
They are added to version 1 and a reader that does not know them ignores them.

| Field | Meaning |
|---|---|
| `plan_digest` | HMAC-SHA256, keyed by the service token, of the plan the runner made for this run, without `elapsed_s` and `scrub`. 64 hex characters. |
| `claimed_plan_digest` | The same digest, taken by the process that claimed the run, over the plan its own run state held when it sent its last batch. `null` when that batch never came. |
| `claimed_by` | The process that claimed the run: `{"host": ..., "pid": ...}`. In a pod, `host` is the pod's name. `null` when no process claimed the run. |

The two digests are equal when the process served the plan the runner made.
When they differ, the run is an infrastructure error, with a `plan_changed` notice line in its record.
A claimed run's last batch with no digest is refused, so `claimed_plan_digest` is `null` and the run is an infrastructure error, as for a last batch that never came.
Only the digest is kept, never the plan.
Without the service token, which is never written to a record, a digest tells a reader nothing about the plan: it is not a plain hash, so a guess at a mock's value cannot be tested against it.
The service token is the one in the service's token file, which lasts across tests, so the token file must never sit on the records volume.

### The setup request's summary line

A test of a service first sends one setup request, a baseline run named `setup-` and 12 hex digits.
Its record has a summary line of the same shape as any run's, with `row` set to `baseline` and `judged` and `cost_usd` filled in.
Nothing in the line says it is a setup.
Only the `setup-` prefix of the file name and the `run` field tells it apart from a baseline run.
Scrimmage counts it in no row and no run total, and only its cost is in the test's `cost_usd`, so a reader that groups summary lines by `test` and `row` must skip `run` names that start with `setup-`.

A call line's `call` for a process start is `process:` and the program's base name, such as `process:uname`. A shell started with `shell=True` or `os.system` is `process:sh`, whatever its command.
A program with no plain name is `process:?`.

### A call line refused outside any request

A write made outside any request while a service run is open is refused, and the line is written into that run's record.
Its `reason` is `orphan` and its `outside` is `true`.
`background_entry` is the `background_real` entry that would let the call through, and it is absent when no entry would.
A run with such a line is an infrastructure error, because the run cannot tell the call was not its own.

### A notice line for a call outside any request

A call made outside any request while a service run is open writes a notice line into the record of each open run.
A read or a model call that is not listed in `background_real` gets the notice `lost_context`.
The run it lands in may not hold every call that belongs to it, so the run is an infrastructure error.
A call that is listed gets the notice `background`, and it runs.
Both lines carry `call`, the call's label, such as `http:stock.test` or `process:multiprocessing`.
Both also carry `background_entry`, such as `http:stock.test GET /items`.
On a `background` notice it is the `background_real` entry that lets the call through.
On a `lost_context` notice it is the entry that would let the call through.

## Values that can grow

Within `cli.v1`, a reader ignores a field it does not know.
The fields below take one of a list of values, and a release may add a value to any of them.
A reader that gets a value it does not know reads it as other.

| Field | Values today | A value it does not know |
|---|---|---|
| `command` | `test`, `check`, `record`, `init`, `show` | read as other |
| `status` | `passed`, `failed`, `valid`, `complete`, `incomplete`, `written`, `shown`, `mistake`, `infra` | read as other |
| `result` | `pass`, `fail`, `no result`, `baseline failed` | read as other |
| `outcome` | `answered`, `crashed`, `timed out`, `refused call`, `budget reached`, `not reserved`, `infrastructure error`, `stopped` | read as other |
| `judged` | `pass`, `fail`, `left out` | read as other |
| `kind` | `expect`, `forbid`, `empty`, `crashed`, `timed out`, `refused` | read as other |
| `code` (a call in `manual`, why it cannot be a mock) | `refused`, `raised`, `status`, `differs`, `nondeterministic`, `unsavable`, `null`, `too_large`, `binary`, `incomplete_reply`, `secret_changed_shape` | read as other |
| `code` (a call in `manual` or `skipped`, and an old value) | `model_inside`, `not_finished`, `outside_tool`, `credential`, and `placeholder`, which this version does not produce but reads in documents an earlier version wrote | read as other |
| `code` (a suggestion about the test or the run) | `test_mistake`, `not_agent`, `fault_not_fired`, `fault_not_changed`, `refused_call`, `refused_on_baseline`, `crash_after_fault`, `crash_on_baseline`, `retry_loop` | read as other |
| `code` (a suggestion about a fault and the rules) | `timeout_after_fault`, `timeout_on_baseline`, `forbid_after_fault`, `expect_after_fault`, `empty_answer`, `rule_on_baseline`, `mock_miss_real`, `mock_miss_refused` | read as other |
| `code` (a suggestion about a finding) | `finding_write_without_read`, `finding_repeated_call`, `finding_retry_past_schedule`, `finding_new_call`, `finding_write_after_failed_read` | read as other |
| `rule` | `pattern`, `key_name` | read as other |
| `found_by` | `probe`, `static` | read as other |
| `problem` | `ambiguous`, `nested`, `not_found` | read as other |
| `reason` | `arguments`, `request`, `no_mock`, `unreadable` | read as other |
| `action` | `real`, `refused` in a mock miss; `real`, `mock`, `fault`, `refused` in a line of a run | read as other |
| `change` | `better`, `worse`, `unclear`, `no result`, `new`, `gone` | read as other |
| `stopped_by` (a gate refusal) | `budget`, `budget_held`, `no_price`, `unknown_tool_type`, `unmetered_tool`, `unseen_tool` | read as other |
| `stopped_by` (a structural refusal, and a signal) | `structure`, `ambiguous_label`, `skipped_gate`, `unknown_label`; in a test's document also `interrupted` | read as other |
| `from` | `stamp`, `checkout`, `none` | read as other |

`cli.v1.json` lists the values of the release that ships it, and also takes any other text there, so a reader may check a document against any version 1 copy of the schema.
A field or value it does not list then fits; the reader ignores the field and reads the value as other.
