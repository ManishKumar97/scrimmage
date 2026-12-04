# The service protocol

This page is for an agent inside a web service.
It says what the runner and the service exchange before the first run, during each run, and when the gate cannot serve a request.
[An agent inside a web service](../agents/service.md) says how to set it up.

## Before the first run

The runner checks the service twice before it sends a run: the probe, and then one setup request.

### The probe

It sends one signed request, marked as a probe, to the service's address.
While nothing listens at that address, or a connection is taken and then reset or closed with no reply, it asks again for up to 30 seconds (`ready_timeout` in `[agent]` sets it), so a script can start the service in the background and run the test at once.
With `start`, a copy that exits ends the wait at once.
If nothing listens by then, the test stops with exit 3 and says so.

Scrimmage in the service answers with a report signed with the same token: its version, its gates and the tools its gates swap.
The report's shape is the [startup report schema](../schemas.md).
If no gated service answers, the test stops with exit 3 and sends nothing more.
The causes are a proxy that dropped Scrimmage's header, a service started without `scrimmage-run`, or without `PYTHONPATH` beginning with the folder `scrimmage path` prints, and `SCRIMMAGE_SERVICE=1`, a token that is another, or an SDK that speaks another protocol version.
The probe carries no protocol marker, since a service answers a stranger as it would without Scrimmage, so a failed probe cannot tell those causes apart.
If the service gates other tools than the file lists, the test stops with exit 2 and prints the two variables to start it with.

### The version rule

Before 1.0 the service and the runner run the same `scrimmage` version.
The report holds the version of `scrimmage` in the service, and the runner compares it with its own.
The same version passes, and nothing is said.
Any other version, even another patch or dev release, stops the test with exit 2 before any run, with one message naming both versions and the install line:

```text
the service runs scrimmage 0.1.0.dev1 and this runner is 0.1.0.dev0; install scrimmage 0.1.0.dev0 in the service
```

A version of `unknown`, from a `scrimmage` with no package metadata, never matches, not even another `unknown`.

Every claim of a run's plan carries the SDK's version too, so a process added later, such as a second worker from another image, is checked at its first run.
A claim from another version, or with no version in it, is refused with `503 version`.
Unlike the other gate codes it stops the test with exit 2, because every run from that process would fail the same way.
A function or a script whose child runs on another venv's SDK is not version-checked: see [limits](../limits/agents.md#programs-and-processes).

### The ping

Before it answers a probe, the service sends one signed request to the control server, through the same connection and certificate check as every other control request.
The control server answers with a random id it made for this test, and the runner checks the id is its own, so the ping proves this runner and not any runner that holds the token.
The report's `control` object holds `reached`, `tls`, `error`, `detail`, `rtt_ms`, `runner_id` and `url`.

- `tls` is `verified`, `none` for `http://` on loopback, the class of the error when the ping failed over `https://`, or `not connected` when every control slot was busy and no ping was tried.
- `error` is the class of the error that stopped the ping, such as `TimeoutError`, on `http://` and `https://` alike, and `null` when the ping was answered or was not tried.
- A runner reads `error`, never `tls`, and an older service that sends no `error` is read as having none.

A new pod is not reachable at once: kube-proxy and the network plugin take a moment to route to it.
When the ping fails with a timeout, a refused connection or a name that does not resolve, the runner probes again every second for up to 30 seconds (`ready_timeout`) from its first probe.
It prints once `scrimmage: waiting for the service to reach the control server at`, the address and what is missing, such as `(the name does not resolve yet)`.
Only the probe is sent again.
No setup request and no run is sent until a ping succeeds, and a run is never sent twice.
A certificate that does not verify, a reply from another runner and an error answered by the control server stop the test at once, as does a ping that was never made because every control slot was busy.

If the ping still fails after the wait, or reached another runner, the test stops with exit 3 before the setup request, sends no run and writes none to the records folder.
The text after `asking:` is the error's own message, which differs between systems; the rest is fixed.

The test stops with one of these messages, by what the ping found.

A timeout, as when a NetworkPolicy or a firewall drops the traffic, or a Service has no ready endpoints under an egress policy that allows only named pods:

```text
the service cannot reach the control server at https://scrimmage:7700 after 30 s of asking: timed out; nothing answered, as when a NetworkPolicy or a firewall drops the traffic, or when the control Service has no ready endpoints and an egress policy allows only named pods; allow the service's pods to reach this runner on port 7700, and check that the Service's selector matches this runner's pod
```

A refused connection, as when a Kubernetes Service has no ready endpoints:

```text
the service cannot reach the control server at https://scrimmage:7700 after 30 s of asking: [Errno 111] Connection refused; nothing listens there, as when a Kubernetes Service has no ready endpoints; check that the Service's selector matches this runner's pod
```

A name that does not resolve:

```text
the service cannot reach the control server at https://scrimmage:7700 after 30 s of asking: [Errno -2] Name or service not known; the name scrimmage does not resolve where the service runs; check the host in SCRIMMAGE_CONTROL_URL and that the Service is in the service's namespace
```

A certificate from another authority, at the first probe:

```text
the service cannot reach the control server at https://scrimmage:7700: ... certificate verify failed ...; check SCRIMMAGE_CONTROL_CA
```

### The clock

Every signed request carries the sender's time, and a request more than 60 seconds from the receiver's clock is refused.
Scrimmage does not measure or correct a gap: each side signs with its own clock.
A gap under 60 seconds changes nothing and is not reported.
Past 60 seconds the service's gate cannot take the probe as one, so it answers a signed `409` that holds no time, and the test stops with exit 3 before the setup request:

```text
the service's clock and this machine's differ by more than 60 s, so every signed request is refused; set both from the same NTP source
```

The service's ping to the control server is a signed request too, so a gap there stops the test with the same message.
NTP, the Network Time Protocol, is what servers use to keep their clocks in step; set the runner's machine and the service's from the same source.

### The setup request

Then it sends the first test's baseline once, as a run named `setup-` and 12 hex digits.
Its record is kept beside the runs, and its model calls count toward the budget and toward the total the test prints, but no row counts it.
Its summary line has the shape of a run's: `row` is `baseline` and `judged` and the cost are filled in.
Only the `setup-` prefix of its file and `run` name tells it apart, and it is never counted in a result.
A reader that groups summary lines by `test` and `row` must skip every run whose name starts with `setup-`.

It must be claimed by Scrimmage in the service, answer 2xx with an answer where `answer` says, refuse nothing, make its model call inside its run, and see no call outside any request.
A refusal names the entry to add, such as `"process:uname"` under `real`, and stops the test with exit 2.
A program with no plain name, such as a path that ends in `/` or a name with a line break, is refused as `process:?`, and no entry in `real` can list it.
A reply with no model call inside the run stops it with exit 3: the run's context is lost on the agent's main path, so every run would be an infrastructure error.

## Each run

Each run is one `POST` with `body` and `headers`, plus one header, `x-scrimmage-run`, that names the run.
The service's gate checks the header, claims the run's plan from the runner, and removes every `x-scrimmage-` header before your app sees the request.
Everything the request does, on its loop, its executor's threads and the tasks and threads it starts, follows that run's plan.
A request with no such header reaches the app untouched, byte for byte, and its calls run as they would without Scrimmage.

A run's record stays open `record_grace_s` after the reply's last byte, so a background task that runs after the reply is in it.
The runner then waits up to `record_wait_s` more for the last lines.
A record whose last lines never came is incomplete, and the run is an infrastructure error.

Each run's last batch also carries a digest of the plan its process used, and the runner compares it with the digest of its own plan.
A run served under another plan is an infrastructure error, and its summary names the process that claimed it in `claimed_by`: [`plan_digest`, `claimed_plan_digest` and `claimed_by`](json/records.md#a-service-runs-summary-line).
A claimed run's last batch with no digest is refused as a bad batch, so its record is incomplete and the run is an infrastructure error.

A streamed reply, such as `text/event-stream`, stops the test with exit 2: this version judges one JSON or text reply per run.

## When the gate answers 503

When the gate cannot run a request under its plan, it answers `503` itself, with the code in an `x-scrimmage-error` header and in a JSON body, `{"error": "<code>"}`, and your app never sees the request:

| Code | Why |
|---|---|
| `bad-run-header` | The header is malformed, appears twice, or carries a MAC made without the token. No control request is made. |
| `no-such-run` | The runner has no such run open: it ended, or never was. |
| `claimed` | Another request claimed this run already, such as a replayed header. |
| `version` | The process runs another Scrimmage version than the runner. The test stops with exit 2 and names both versions. |
| `clock` | The control server refused the claim because the service's clock and the runner's differ by more than 60 seconds, as after a clock jump during the test. The test stops with exit 3 at that run, sends no further run, and says to set both clocks from the same NTP source. |
| `plan-unavailable` | No control slot was free in about 250 ms, the runner could not be reached, or the plan names a tool or a package the service does not gate. |
| `structure` | The process found a library it cannot gate after it started listening. Plain requests are still served. |

The runner reads each of the others as an infrastructure error for that run, exit 3, and the test goes on.
A reply that only looks like the gate's, or a run whose plan was never claimed, stops the test with exit 3: a process without Scrimmage answered it.

## Control slots

Each process sends at most 8 control requests at once, so 8 processes fill the control server's 64 connections.
A connection past those waits until one frees, or for up to 10 seconds, and then its run is an infrastructure error.
Each run's summary says how busy its process was, as [`control_busy` and `control_p99_ms`](json/result.md#scrimmage-test-json): both describe the process, not the run.
A `control_p99_ms` rising toward 80 ms is the warning before runs end with `plan-unavailable`.
