# Safety

<!-- context -->
A test runs your agent many times.
A tool that changes data, such as `refund_order`, must never run for real by accident.

Scrimmage stops that for [gated](concepts/calls.md#gate) calls.

??? note "Checked by"
    `tests/test_runner.py::test_an_unlisted_write_tool_ends_its_run_as_refused`

<!-- context -->
The calls it does not gate are on [Limits](limits/calls.md).

Nothing can reliably tell a read from a write by looking at a tool, so Scrimmage does not try.

??? note "Checked by"
    - `tests/test_decide.py::test_an_unlisted_unmocked_tool_is_refused`
    - `tests/test_mcp.py::test_a_read_only_hint_is_quoted_and_never_trusted`

<!-- context -->
This page has the rules each gate applies, call by call.
Where your data goes, the control channel, records and how to report a problem are on [Security](security.md).

## A gated tool is refused unless the test allows it

A gated tool call, MCP tool call or web write other than a `GET` or `HEAD` runs for real only if the test lists it under `real`. A call the test mocks does not run at all.

??? note "Checked by"
    - `tests/test_decide.py::test_a_mock_wins_over_real`
    - `tests/test_decide.py::test_a_listed_tool_runs_for_real`
    - `tests/test_decide.py::test_an_unlisted_unmocked_tool_is_refused`
    - `tests/test_langgraph.py::test_an_unlisted_write_tool_is_refused_and_never_runs`
    - `tests/test_mcp.py::test_an_unlisted_tool_is_refused_and_never_reaches_the_server`
    - `tests/test_web_requests.py::test_every_method_but_get_and_head_is_refused`
    - `tests/test_tool_gate.py::test_a_mocked_tools_body_never_runs`
    - `tests/test_mcp.py::test_the_server_never_sees_a_mocked_or_faulted_call`
    - `tests/test_web_requests.py::test_a_mocked_write_is_answered_and_never_sent`
    - `tests/test_http_gate.py::test_a_mocked_web_request_is_answered_by_the_mock_and_never_sent`

In a service, a write made outside any request runs only if `background_real` lists it.

??? note "Checked by"
    - `tests/test_threadctx.py::test_an_outside_write_listed_under_background_real_passes_and_one_under_real_alone_does_not`
    - `tests/test_threadctx.py::test_background_real_lets_an_outside_call_through_and_never_a_call_inside_a_run`

A [gated](concepts/calls.md#gate) tool call runs for real only if it is listed under `[agent] real`, in your program or in a child process that joined the run.

??? note "Checked by"
    - `tests/test_decide.py::test_a_listed_tool_runs_for_real`
    - `tests/test_decide.py::test_an_unlisted_unmocked_tool_is_refused`
    - `tests/test_scripts.py::test_a_childs_write_is_refused_and_its_process_is_in_the_record`

Any tool can be mocked instead, write tools included, so a test can give `refund_order` a fixed reply and see what the agent does next.

??? note "Checked by"
    - `tests/test_tool_gate.py::test_a_mocked_tools_body_never_runs`
    - `tests/test_decide.py::test_a_mock_wins_over_real`

| Tool call, not mocked | Listed under `real` | What happens |
|---|---|---|
| `tool:check_inventory` | yes | Runs for real |
| `tool:refund_order` | no | Refused; the run stops as "refused call" |

??? note "Checked by"
    - `tests/test_decide.py::test_a_listed_tool_runs_for_real`
    - `tests/test_decide.py::test_an_unlisted_unmocked_tool_is_refused`
    - `tests/test_runner.py::test_an_unlisted_write_tool_ends_its_run_as_refused`

A refused call raises `ScrimmageRefused`, an error of Scrimmage's own.
Its message names the call and the two fixes: mock it, or add it to `real` if it is safe.

??? note "Checked by"
    - `tests/test_tool_gate.py::test_a_refused_tool_names_the_call_and_the_two_fixes`
    - `tests/test_web_requests.py::test_every_method_but_get_and_head_is_refused`
    - `tests/test_process_gate.py::test_the_refusal_names_the_program_the_line_to_add_and_the_shell_limit`

<!-- context -->
Your code, or a framework, might swallow that error and carry on, and the next tool could be another write.

So one refusal ends the run: Scrimmage fails every gated call after it, and the runner stops the program.

??? note "Checked by"
    - `tests/test_tool_gate.py::test_the_first_refusal_makes_every_later_call_fail`
    - `tests/test_langgraph.py::test_after_a_refusal_every_later_tool_fails_at_once`
    - `tests/test_mcp.py::test_a_swallowed_refusal_stops_every_later_tool_call`
    - `tests/test_runner.py::test_a_refused_run_is_stopped_even_if_the_agent_carries_on`

If you have decided every tool is safe, write `real = ["tool:*"]`; the run table then says so in its header.

??? note "Checked by"
    `tests/test_cli_json.py::test_the_tool_star_line_is_the_first_warning_end_to_end`

This does not cover a call that misses a mock with `args`: such a gated call is refused unless its label is under `real` by name, because `tool:*` includes tools that write.

??? note "Checked by"
    - `tests/test_decide.py::test_a_miss_under_a_wildcard_is_refused`
    - `tests/test_recorded_mocks.py::test_a_miss_under_a_wildcard_is_refused_and_never_runs`

A mock with no `args` on a tool that writes answers every call and hides any difference between calls; `args` pins it to the arguments you name.

??? note "Checked by"
    - `tests/test_decide.py::test_a_hand_written_mock_answers_every_call`
    - `tests/test_decide.py::test_a_hand_written_mock_with_args_answers_only_those_arguments`

## A tool the gate cannot reach

A listed tool your code also keeps in a module-level dict, list, tuple or set, or one level inside one, stops the test before the agent runs.

??? note "Checked by"
    - `tests/test_held_tools.py::test_a_tool_a_container_still_holds_stops_the_test_before_it_runs`
    - `tests/test_held_tools.py::test_each_plain_container_that_holds_the_function_stops_the_import`

One kept on an object or wrapped, such as in a `functools.partial` or a tool object, stops the whole test when the model asked for it and the call did not reach the gate.

??? note "Checked by"
    - `tests/test_held_tools.py::test_a_tool_the_model_asked_for_that_skipped_the_gate_stops_the_test`
    - `tests/test_held_tools.py::test_a_skipped_gate_stops_the_whole_test_so_the_tool_runs_at_most_once_per_started_run`

By then it has run for real once in each run that reached it: once with `parallel = 1`, in at most N runs with `parallel = N` (4 by default for a function or script agent), and once for each call when a reply calls it several times.

??? note "Checked by"
    - `tests/test_held_tools.py::test_a_skipped_gate_stops_the_whole_test_so_the_tool_runs_at_most_once_per_started_run`
    - `tests/test_held_tools.py::test_a_reply_that_asks_twice_needs_two_calls_at_the_gate`
    - `tests/test_service_config.py::test_parallel_defaults_to_one_for_a_service_and_four_for_a_function_agent`

A tool under `tools` is gated by replacing its module attribute once its module has run.

??? note "Checked by"
    - `tests/test_held_tools.py::test_a_tool_called_through_its_module_is_gated_as_before`
    - `tests/test_held_tools.py::test_a_container_filled_from_the_module_attribute_after_the_swap_holds_the_gate`

Code that kept the real function somewhere else while that module loaded, such as in a registry, a list of tools, an object or a `functools.partial`, can call it past the gate.

??? note "Checked by"
    - `tests/test_held_tools.py::test_a_registry_that_keeps_the_function_its_decorator_wraps_stops_the_import`
    - `tests/test_held_tools.py::test_a_tool_the_model_asked_for_that_skipped_the_gate_stops_the_test`

Two checks stop such a test as a mistake.

??? note "Checked by"
    - `tests/test_held_tools.py::test_a_tool_a_container_still_holds_stops_the_test_before_it_runs`
    - `tests/test_held_tools.py::test_a_tool_the_model_asked_for_that_skipped_the_gate_stops_the_test`

1. As the module loads, Scrimmage reads the containers your own modules hold at module level: a dict, list, tuple, set or frozenset, as a global or one level down.
   One that holds the function stops the test before the agent runs and before any call, and names the place, such as `acme.registry.REGISTRY['refund_order']`.

    ??? note "Checked by"
        - `tests/test_held_tools.py::test_a_tool_a_container_still_holds_stops_the_test_before_it_runs`
        - `tests/test_held_tools.py::test_each_plain_container_that_holds_the_function_stops_the_import`

2. In a run, when a real model reply asks for a listed tool, and a later model request carries that call back with its answer while no call to the tool reached the gate, the run stops: "the model asked for refund_order, a tool under [agent] tools,
   and the agent sent the model an answer to that call, though no call to refund_order reached the gate".

    ??? note "Checked by"
        - `tests/test_held_tools.py::test_a_tool_the_model_asked_for_that_skipped_the_gate_stops_the_test`
        - `tests/test_held_tools.py::test_a_skipped_gate_stops_the_whole_test_so_the_tool_runs_at_most_once_per_started_run`

   This finds the tool wherever it was held, on an object or in a partial too, but only after the call: if the agent ran the tool, it ran for real, mocked or not.

??? note "Checked by"
    - `tests/test_held_tools.py::test_a_tool_the_model_asked_for_that_skipped_the_gate_stops_the_test`
    - `tests/test_held_tools.py::test_every_tool_a_reply_calls_is_read_on_both_openai_apis_and_anthropic`

   It stops the whole test, as the budget does: no other run, row or test starts, and runs already going are stopped.

??? note "Checked by"
    `tests/test_held_tools.py::test_a_skipped_gate_stops_the_whole_test_so_the_tool_runs_at_most_once_per_started_run`

   <!-- context -->
   A real tool call running in one of them is cut off where it is, so its side effect may be partial; how each kind of agent stops is on [Limits](limits/agents.md).

   So the tool runs for real once in each run that reached it before the stop: once with `parallel = 1`, and in at most N runs with `parallel = N`.

??? note "Checked by"
    `tests/test_held_tools.py::test_a_skipped_gate_stops_the_whole_test_so_the_tool_runs_at_most_once_per_started_run`

   `parallel` defaults to 4 for a function or script agent and to 1 for a service, so with the default up to 4 runs of a function or script agent can each reach the tool.

??? note "Checked by"
    `tests/test_service_config.py::test_parallel_defaults_to_one_for_a_service_and_four_for_a_function_agent`

   A reply that calls it several times runs each call before the answer goes back.

??? note "Checked by"
    `tests/test_held_tools.py::test_a_reply_that_asks_twice_needs_two_calls_at_the_gate`

Both hold for every listed tool, mocked, refused or under `real`.

??? note "Checked by"
    - `tests/test_held_tools.py::test_a_tool_a_container_still_holds_stops_the_test_before_it_runs`
    - `tests/test_held_tools.py::test_a_tool_the_model_asked_for_that_skipped_the_gate_stops_the_test`

Each ends the run as "refused call": the record has a refused `tool:refund_order` line, marked `by_config`, whose `mistake` is the message, and the exit code is 2.

??? note "Checked by"
    - `tests/test_held_tools.py::test_a_tool_a_container_still_holds_stops_the_test_before_it_runs`
    - `tests/test_held_tools.py::test_a_tool_the_model_asked_for_that_skipped_the_gate_stops_the_test`
    - `tests/test_held_tools.py::test_a_skipped_gate_shows_as_stopped_by_in_the_json`

Its reason is `held` for the first check, which ends the row, and `skipped_gate` for the second, which ends the whole test: `--json` shows `stopped_by` as `skipped_gate`, and the report says "a call to a listed tool skipped its gate,
so the test stopped before any other run started; rows without runs have no result".

??? note "Checked by"
    - `tests/test_held_tools.py::test_each_plain_container_that_holds_the_function_stops_the_import`
    - `tests/test_held_tools.py::test_a_skipped_gate_shows_as_stopped_by_in_the_json`
    - `tests/test_held_tools.py::test_a_skipped_gate_stops_the_whole_test_so_the_tool_runs_at_most_once_per_started_run`

<!-- context -->
The fix is the same: call the tool through its module when the agent calls it, such as `tools.refund_order(...)` or `getattr(tools, name)(...)`, and keep names, not functions, in a registry.

The scan reads only those five container types and their subclasses: a `types.MappingProxyType`, a `collections.UserDict` or `UserList`, or another mapping or sequence is not read, and neither is an object or a closure.

??? note "Checked by"
    `tests/test_held_tools.py::test_a_framework_or_a_holder_that_is_no_container_never_stops_the_import`

<!-- context -->
What neither check finds is on [Limits](limits/calls.md#tools-and-frameworks).

## What a model request may do

Model calls run for real, because they are what is being tested.

??? note "Checked by"
    `tests/test_decide.py::test_a_model_call_runs_for_real_unless_a_fault_fires`

<!-- context -->
What else a model request carries is checked as follows:

- A hosted MCP server can change data at the provider, where no gate can see it. A request that offers one is never sent unless you list it as `hosted:mcp/<label>` under `real`.

    ??? note "Checked by"
        - `tests/test_hosted_tools.py::test_an_unlisted_hosted_mcp_server_is_never_sent`
        - `tests/test_hosted_tools.py::test_a_listed_hosted_mcp_server_is_sent`

- A tool of a type Scrimmage does not know stops the test, so a new provider feature costs a table update, never a safety gap.

    ??? note "Checked by"
        `tests/test_hosted_tools.py::test_an_unknown_tool_type_stops_the_test_naming_it`

- A tool the model is offered that no gate sees could run for real unchecked, so the request is not sent and the test stops.

    ??? note "Checked by"
        `tests/test_hosted_tools.py::test_a_tool_no_gate_sees_stops_the_test_before_any_model_call`

- A gated chat request whose body Scrimmage cannot read is refused, because the tools in it cannot be checked.

    ??? note "Checked by"
        `tests/test_http_gate.py::test_a_chat_body_the_gate_cannot_read_is_refused`

- When a fault names a model, a gated call its label names with no model name Scrimmage can read is refused with `unreadable_model`, because the fault could hit the wrong call. See [Failing one model](faults/model-calls.md#a-request-with-no-name-scrimmage-can-read).

    ??? note "Checked by"
        - `tests/test_decide.py::test_a_call_with_no_readable_name_is_refused_when_a_fault_names_a_model`
        - `tests/test_http_gate.py::test_a_call_with_no_readable_name_is_refused_and_never_sent`

- Any other write to a model host, such as starting a fine-tuning job, is a gated web request, so it is refused unless `real` lists it.

    ??? note "Checked by"
        - `tests/test_decide.py::test_a_write_to_a_model_host_that_is_not_a_model_call_is_refused`
        - `tests/test_http_gate.py::test_a_write_to_a_host_that_is_not_a_model_host_is_refused`

- A gated model call redirected to a host that is not a model host is refused, so it cannot leave the budget behind. If your gateway really does redirect to another host, name that host under `model_hosts`.

    ??? note "Checked by"
        - `tests/test_http_gate.py::test_a_redirect_off_the_model_hosts_is_refused_and_named`
        - `tests/test_http_gate.py::test_a_redirect_to_a_named_gateway_is_followed`

## What a web request may do

A web request through httpx, httpx2, requests, urllib3, urllib.request, http.client or aiohttp is decided by its method, its path and the host in its own URL.

??? note "Checked by"
    - `tests/test_web_requests.py::test_every_method_but_get_and_head_is_refused`
    - `tests/test_web_requests.py::test_real_can_list_a_host_a_method_or_one_path`
    - `tests/test_hosted_tools.py::test_model_addresses_match_by_path_and_method`

| Web request, not mocked | Listed under `real` | What happens |
|---|---|---|
| `GET` or `HEAD` | either way | Runs for real |
| `POST`, `PUT`, `PATCH`, `DELETE` or any other method | yes | Runs for real |
| `POST`, `PUT`, `PATCH`, `DELETE` or any other method | no | Refused; the run stops as "refused call" |

??? note "Checked by"
    - `tests/test_web_requests.py::test_get_and_head_run_for_real`
    - `tests/test_web_requests.py::test_every_method_but_get_and_head_is_refused`
    - `tests/test_web_requests.py::test_real_can_list_a_host_a_method_or_one_path`

Each hop of a redirect is decided on its own, so a redirect cannot turn a read into a write that goes unchecked.

??? note "Checked by"
    - `tests/test_web_requests.py::test_each_hop_of_a_redirect_is_decided_on_its_own`
    - `tests/test_web_requests.py::test_a_redirected_get_stays_a_get_and_is_recorded_per_hop`

A refusal here ends the run, as it does for a tool.

??? note "Checked by"
    - `tests/test_web_requests.py::test_a_refusal_poisons_the_run_for_later_reads`
    - `tests/test_runner.py::test_a_refused_run_is_stopped_even_if_the_agent_carries_on`

A web `GET` or `HEAD` runs for real, even when the service changes data on it, so mock a `GET` that writes.

??? note "Checked by"
    - `tests/test_web_requests.py::test_get_and_head_run_for_real`
    - `tests/test_web_requests.py::test_every_method_but_get_and_head_is_refused`

The same rule holds for requests, urllib3, urllib.request, http.client and aiohttp: with the write not listed, the server receives none of them, and each one is a refused line with the reason `web_write`.

??? note "Checked by"
    - `tests/web_corpus/test_corpus.py::test_a_write_the_test_does_not_list_never_reaches_the_server`
    - `tests/test_urllib3_gate.py::test_every_write_method_is_refused_and_the_server_sees_nothing`
    - `tests/test_http_client_gate.py::test_every_write_method_is_refused_and_the_server_sees_nothing`
    - `tests/test_aiohttp_gate.py::test_every_write_method_is_refused_and_the_server_sees_nothing`

A write the test lists reaches the server once, so the corpus does not pass by refusing everything.

??? note "Checked by"
    - `tests/web_corpus/test_corpus.py::test_the_control_twin_with_the_write_listed_reaches_the_server_once`
    - `tests/test_urllib3_gate.py::test_a_write_the_test_lists_runs_once`
    - `tests/test_http_client_gate.py::test_a_write_the_test_lists_runs_once`
    - `tests/test_aiohttp_gate.py::test_a_write_the_test_lists_runs_once`

A mock or a refusal opens no socket, so no connection and no TLS handshake starts, and a redirect hop is decided on its own host and method.

??? note "Checked by"
    - `tests/test_urllib3_gate.py::test_a_mock_answers_and_opens_no_socket`
    - `tests/test_urllib3_gate.py::test_a_refused_write_over_https_opens_no_socket_and_starts_no_handshake`
    - `tests/test_urllib3_gate.py::test_each_hop_of_a_redirect_is_decided`
    - `tests/test_http_client_gate.py::test_a_mock_answers_and_opens_no_socket`
    - `tests/test_http_client_gate.py::test_a_redirect_to_another_host_is_decided_again_on_that_host`
    - `tests/test_aiohttp_gate.py::test_a_mock_answers_and_opens_no_socket`
    - `tests/test_aiohttp_gate.py::test_each_hop_of_a_307_is_decided_on_its_own_and_the_second_is_refused`

A connection fault injected on a requests, urllib3, urllib.request, http.client or aiohttp call raises the exception a real failure raises, with the same chain of causes, so the agent's own error handling is the one that is tested.

??? note "Checked by"
    - `tests/test_urllib3_faults.py::test_an_injected_fault_raises_what_the_real_failure_raises`
    - `tests/test_http_client_faults.py::test_an_injected_fault_raises_what_the_real_failure_raises`
    - `tests/test_aiohttp_faults.py::test_an_injected_connection_fault_raises_what_the_real_failure_raises`
    - `tests/test_aiohttp_faults.py::test_an_injected_timeout_raises_what_a_server_that_stalls_raises`

A model call sent through requests, urllib3, urllib.request, http.client or aiohttp, which are gated but not budgeted, is refused as a mistake in the test, because it would run with no budget.

??? note "Checked by"
    - `tests/test_urllib3_models.py::test_a_post_to_a_listed_model_host_is_refused_as_a_setup_mistake`
    - `tests/test_http_client_models.py::test_a_post_to_a_listed_model_host_is_refused_as_a_setup_mistake`
    - `tests/test_aiohttp_models.py::test_a_post_to_a_listed_model_host_is_refused_as_a_setup_mistake`
    - `tests/web_corpus/test_corpus.py::test_a_model_call_through_requests_is_a_setup_mistake_and_exits_2`

<!-- context -->
A raw socket is not gated.

Only your listed tools guard a write sent with one: a gated tool under `tools` that is neither mocked nor under `real` never runs when the agent calls it through its module, so the write inside it never happens.

??? note "Checked by"
    - `tests/test_runner.py::test_an_unlisted_write_tool_ends_its_run_as_refused`
    - `tests/test_tool_gate.py::test_a_mocked_tools_body_never_runs`

A run that sends a request through a botocore pool or built by hand with `putrequest`, says so in the report, with the library, the host and the method.

??? note "Checked by"
    - `tests/test_ungated.py::test_a_request_through_an_ungated_client_writes_one_notice`
    - `tests/test_ungated.py::test_a_pool_of_botocore_stays_ungated_and_is_reported_under_its_name`
    - `tests/test_report_text.py::test_a_test_whose_runs_sent_ungated_requests_gets_one_warning_line`

A request a gate decided is one line in the record and is never also reported as one that went around the gate.

??? note "Checked by"
    - `tests/test_ungated.py::test_one_request_through_each_of_seven_gated_clients_is_one_decided_line_and_no_notice`
    - `tests/test_http_client_gate.py::test_urllib3_and_requests_never_send_through_http_clients_request`
    - `tests/test_http_client_gate.py::test_a_urllib3_connection_that_calls_http_clients_request_is_decided_once`

A write sent that way is not stopped.

??? note "Checked by"
    - `tests/test_ungated.py::test_a_request_through_an_ungated_client_writes_one_notice`
    - `tests/test_report_text.py::test_the_ungated_line_changes_neither_the_table_nor_the_exit_code`

<!-- context -->
A raw socket, pycurl or grpc is not reported at all.
See [Limits](limits/calls.md#web-requests-and-recorded-mocks).

## What an MCP tool may do

A gated MCP tool call is refused unless a test mocks it or `real` lists it, like a Python tool.

??? note "Checked by"
    - `tests/test_mcp.py::test_an_unlisted_tool_is_refused_and_never_reaches_the_server`
    - `tests/test_mcp.py::test_a_listed_tool_runs_for_real`
    - `tests/test_mcp.py::test_the_server_never_sees_a_mocked_or_faulted_call`

| MCP tool call, not mocked | Listed under `real` | What happens |
|---|---|---|
| `mcp:docs/search` | yes | Runs for real |
| `mcp:docs/delete_doc` | no | Refused; the run stops as "refused call" |

??? note "Checked by"
    - `tests/test_mcp.py::test_a_listed_tool_runs_for_real`
    - `tests/test_mcp.py::test_an_unlisted_tool_is_refused_and_never_reaches_the_server`

A gated tool the server marks as read-only is refused all the same, because that mark is only a hint from the server.
The refusal says so.

??? note "Checked by"
    `tests/test_mcp.py::test_a_read_only_hint_is_quoted_and_never_trusted`

A refusal happens at the MCP gate, so over streamable HTTP the server never sees the call.

??? note "Checked by"
    `tests/test_mcp.py::test_an_unlisted_tool_is_refused_and_never_reaches_the_server`

Requests that are not tool calls, such as `tools/list`, pass; a gated request Scrimmage does not know is refused. See [MCP tools](mcp.md).

??? note "Checked by"
    - `tests/test_mcp.py::test_the_server_is_listed_once_per_label_per_run`
    - `tests/test_mcp.py::test_a_tool_the_server_lists_can_be_offered_to_the_model`
    - `tests/test_mcp.py::test_a_request_this_release_does_not_know_is_gated_not_passed`

<!-- context -->
Some of the requests that pass can still do harm.
`resources/read`, `prompts/get`, `completion/complete` and `resources/subscribe` run code on the server, and a server can do anything in that code, such as count a read or send an email.
Scrimmage does not stop them, because nothing marks which ones are safe.

Each one leaves a line in the record with the action `real`, so you can see that it happened.

??? note "Checked by"
    `tests/test_mcp.py::test_a_request_a_server_could_act_on_passes_and_leaves_a_line`

<!-- context -->
If a stray one would do real harm, point the test at a server that cannot do it.

If a label such as `mcp:search` could mean a tool on two servers, the test stops at the first call after both servers are known, so from then on a read on one server cannot be taken for a write on another.

??? note "Checked by"
    - `tests/test_mcp.py::test_a_label_two_servers_match_stops_the_test`
    - `tests/test_mcp.py::test_a_real_label_two_servers_match_stops_the_test_too`

<!-- context -->
A call made before the second server was listed or called goes by that label. See [Limits](limits/calls.md#mcp-tools).

## Child processes

The rules above reach every process that joined the run, so a child's gated `refund_order` is refused like your program's, and the refusal ends the run.

??? note "Checked by"
    - `tests/test_scripts.py::test_a_childs_write_is_refused_and_its_process_is_in_the_record`
    - `tests/test_scripts.py::test_the_bot_answers_and_its_child_is_refused`
    - `tests/test_other_python.py::test_with_children_set_a_python_with_scrimmage_is_gated`

A forked child's refusal reaches the runner before the error reaches your code, so it is not lost when the child ends with `os._exit`.

??? note "Checked by"
    - `tests/test_scripts.py::test_a_forked_childs_refusal_is_not_lost`
    - `tests/test_scripts.py::test_a_childs_refusal_arrives_before_a_child_that_skips_its_exit_steps`

A child that cannot get its plan refuses each call, and the run is an infrastructure error.

??? note "Checked by"
    - `tests/test_bootstrap.py::test_a_child_with_no_plan_refuses_every_call`
    - `tests/test_scripts.py::test_a_child_that_cannot_get_its_plan_is_an_infrastructure_error`

A Python child that would not join, because it has its own environment or a flag such as `-I`, is a gated start and is refused where it starts, unless `real` lists `process:python`.

??? note "Checked by"
    - `tests/test_process_gate.py::test_a_python_child_with_its_own_environment_is_refused`
    - `tests/test_process_gate.py::test_a_flag_that_skips_the_startup_file_is_refused`
    - `tests/test_process_gate.py::test_listing_the_label_lets_it_run_and_leaves_a_line`

Every other program start in a run is a gated start too, as it is in a service: it is refused unless `real` lists `process:<program>`, such as `process:sh` or `process:rg`.

??? note "Checked by"
    - `tests/test_process_gate.py::test_a_function_that_starts_a_shell_is_refused_and_it_never_runs`
    - `tests/test_process_gate.py::test_listing_the_program_lets_the_start_run_and_leaves_a_line`
    - `tests/test_process_gate.py::test_a_shell_a_script_starts_is_refused_and_never_runs`

That covers `subprocess`, `os.system`, `os.popen`, `os.exec*`, `os.spawn*`, `os.posix_spawn`, `os.posix_spawnp`, `pty.spawn` and `asyncio`'s `create_subprocess_exec` and `create_subprocess_shell`, with `shell=True` or not.

??? note "Checked by"
    - `tests/test_process_gate.py::test_a_shell_a_script_starts_is_refused_and_never_runs`
    - `tests/test_process_gate.py::test_os_popen_and_posix_spawnp_are_decided`
    - `tests/test_service_processes.py::test_asyncio_os_pty_and_exec_starts_in_a_run_are_refused`
    - `tests/test_service_processes.py::test_every_process_start_in_a_run_is_refused_unless_listed`

Only the start itself is decided: `process:sh` lets every shell command through, whatever the command, so list it only if every command the agent can run is safe.

??? note "Checked by"
    - `tests/test_process_gate.py::test_the_refusal_names_the_program_the_line_to_add_and_the_shell_limit`
    - `tests/test_process_gate.py::test_listing_another_program_does_not_let_a_shell_through`

A start is decided by the program's name, whether or not Scrimmage can find the file, since the child may search another `PATH`.

??? note "Checked by"
    - `tests/test_process_gate.py::test_a_command_this_process_cannot_find_is_still_decided_by_its_name`
    - `tests/test_process_gate.py::test_a_start_is_still_a_start_when_its_search_path_is_not_this_ones`

A program the run's own Python starts and that joins the run is not decided, since its own calls are.

??? note "Checked by"
    - `tests/test_process_gate.py::test_the_runs_own_python_still_follows_the_old_rule`
    - `tests/test_scripts.py::test_python_then_python_makes_the_second_a_child_with_no_faults`

<!-- context -->
A start made from outside Python, such as `env -i python x` run by a shell script, is not seen. See [Limits](limits/agents.md#a-function-or-a-script-agent).

A tool listed under `real` that starts a program, such as an agent's shell tool, needs the program listed too.

??? note "Checked by"
    `tests/test_process_gate.py::test_a_real_tool_that_runs_a_shell_needs_the_program_listed_too`

`scrimmage init --probe` decides none of these, so a probe is not stopped by a start before the first model request.

??? note "Checked by"
    `tests/test_init.py::test_a_shell_the_function_starts_before_its_first_request_does_not_stop_the_probe`

So a rerun never reaches a write through a gated child: the child joins and is refused, or never starts.

??? note "Checked by"
    - `tests/test_scripts.py::test_a_rerun_never_reaches_a_write_through_a_child`
    - `tests/test_scripts.py::test_a_childs_write_is_refused_and_its_process_is_in_the_record`

<!-- context -->
The exceptions are all in [Limits](limits/agents.md#a-function-or-a-script-agent) and [Limits](limits/calls.md).

A program on another Python is not gated, and it may be something unrelated, such as `pip`, so it is decided as any program is: it runs only if `real` lists it, such as `process:python` or `process:pip`.

??? note "Checked by"
    - `tests/test_process_gate.py::test_another_python_is_a_program_start_like_any_other`
    - `tests/test_process_gate.py::test_a_venv_elsewhere_on_this_binary_is_another_python_and_is_decided`

Once listed it runs untouched.
It cannot import a module that holds a tool under `tools`, or run that file: the import fails or the program stops, and the run ends as "refused call".

??? note "Checked by"
    - `tests/test_other_python.py::test_pip_on_another_python_runs_untouched_and_prints_nothing_extra`
    - `tests/test_other_python.py::test_a_tool_in_the_program_on_another_python_stops_it`
    - `tests/test_other_python.py::test_a_listed_tool_on_another_python_does_not_run_and_the_run_says_so`

<!-- context -->
A web request or an MCP call from a program on another Python is not stopped. See [Limits](limits/agents.md#a-function-or-a-script-agent).

## An agent inside a web service

In a service, a run is one request in a process that serves many others, so the gates also decide every process start and every send to another process.

??? note "Checked by"
    - `tests/test_service_processes.py::test_every_process_start_in_a_run_is_refused_unless_listed`
    - `tests/test_service_processes.py::test_multiprocessing_send_points_refuse_under_a_run`

Every program a service run starts is a gated start and is refused until `real` lists it, with the exact line to add in the error, the setup request's message and the report, such as:

```text
kubectl was started inside a test run, and service runs refuse every process start. Add "process:kubectl" to [agent] real if it is safe.
```

??? note "Checked by"
    - `tests/test_service_processes.py::test_every_process_start_in_a_run_is_refused_unless_listed`
    - `tests/test_service_processes.py::test_a_service_child_refusal_names_the_real_entry_in_the_error_setup_and_report`

The setup request finds such a start before any run and stops the test with exit 2, naming the entry.

??? note "Checked by"
    - `tests/test_service_processes.py::test_a_service_child_refusal_names_the_real_entry_in_the_error_setup_and_report`
    - `tests/test_service_processes.py::test_a_service_child_refusal_is_by_config_and_a_hidden_shell_out_is_a_setup_mistake`

These are refused under a run too, with no entry that lists them:

??? note "Checked by"
    - `tests/test_service_processes.py::test_a_listed_entry_never_lets_a_send_to_another_process_through`
    - `tests/test_service_processes.py::test_a_listed_fork_entry_never_lets_a_fork_through`

- a fork: `os.fork`, `os.forkpty`, and so `pty.spawn` and `os.spawnv`;

    ??? note "Checked by"
        - `tests/test_service_processes.py::test_a_fork_in_a_service_run_is_refused_and_outside_a_run_is_untouched`
        - `tests/test_service_processes.py::test_forkpty_in_a_run_is_refused`
        - `tests/test_service_processes.py::test_a_direct_spawnv_passfds_in_a_run_is_decided`

- `multiprocessing`'s `Process.start`, and a manager's start;

    ??? note "Checked by"
        - `tests/test_service_processes.py::test_a_multiprocessing_process_started_in_a_run_is_refused`
        - `tests/test_service_processes.py::test_a_manager_started_or_sent_to_in_a_run_is_refused`

- the sends of `multiprocessing`'s `Queue`, `JoinableQueue` and `SimpleQueue`, and of loky's `Queue` and `SimpleQueue` (`put` and `put_nowait`), and of a `Pipe`'s connection (`send` and `send_bytes`), a manager's proxy calls included;

    ??? note "Checked by"
        - `tests/test_service_processes.py::test_multiprocessing_send_points_refuse_under_a_run`
        - `tests/test_service_processes.py::test_a_runs_send_on_a_queues_pipe_is_refused_whatever_its_feeder_dropped`

- a process pool's task, on `Pool` and on `ProcessPoolExecutor` and loky's, a `Pool`'s making, and their `close`, `terminate` and `shutdown`;

    ??? note "Checked by"
        - `tests/test_service_processes.py::test_a_process_pool_made_before_the_run_is_refused_under_a_run`
        - `tests/test_service_processes.py::test_a_joblib_loky_executor_made_before_the_run_is_refused`
        - `tests/test_service_processes.py::test_executor_shutdown_inside_a_run_is_refused`

- a subinterpreter: `InterpreterPoolExecutor.submit`, `Interpreter.exec`, `call` and `call_in_thread`, and a subinterpreter queue's `put`.

    ??? note "Checked by"
        - `tests/test_service_processes.py::test_an_interpreter_pool_executor_submit_in_a_run_is_refused`
        - `tests/test_service_processes.py::test_interpreter_exec_in_a_run_is_refused`
        - `tests/test_service_processes.py::test_interpreter_call_in_a_run_is_refused`
        - `tests/test_service_processes.py::test_interpreter_call_in_thread_in_a_run_is_refused`
        - `tests/test_service_processes.py::test_a_put_on_a_subinterpreters_queue_in_a_run_is_refused`

A queue's feeder thread sends only the items a decided `put` added, by identity.

??? note "Checked by"
    - `tests/test_service_processes.py::test_an_item_a_run_adds_to_a_queues_buffer_is_never_sent`
    - `tests/test_service_processes.py::test_a_feeders_pickled_bytes_pass_only_on_its_own_pipe`

<!-- context -->
Their contents at pickling time are not checked: an item a run changes while it waits in the buffer is sent as changed.

A send made while an item is pickled, such as one a reducer makes, is decided as any other send.

??? note "Checked by"
    - `tests/test_service_processes.py::test_a_send_made_while_a_decided_item_is_pickled_is_refused`
    - `tests/test_service_processes.py::test_a_runs_send_while_a_decided_item_is_pickled_is_refused`

An item put in a queue's buffer some other way is a gated send and is refused when the feeder reaches it, even after the run closed, and every run open at that moment is told.

??? note "Checked by"
    - `tests/test_service_processes.py::test_an_item_a_run_left_in_a_queues_buffer_is_refused_after_the_run_closed`
    - `tests/test_service_processes.py::test_every_run_open_when_a_feeder_refuses_an_item_gets_the_refusal`

<!-- context -->
Any other way to reach another process is not gated, such as shared memory, a signal or a socket of your own. See [Limits](limits/agents.md#an-agent-inside-a-web-service).

Python's resource tracker, which `multiprocessing` needs for its locks, queues and shared memory, is started once, before any request, in the process that serves the app as it loads it, or in uvicorn's supervisor before it starts its workers, so a run that makes a lock starts nothing.

??? note "Checked by"
    - `tests/test_service.py::test_a_service_starts_one_resource_tracker_and_the_tracker_starts_none`
    - `tests/test_service_processes.py::test_uvicorns_supervisor_starts_the_tracker_before_it_runs_its_workers`
    - `tests/test_service_processes.py::test_the_shared_tracker_started_with_the_service_lets_a_run_make_a_lock_with_no_start`

A Python that only inherits the service's settings and never serves starts no tracker.

??? note "Checked by"
    `tests/test_service.py::test_a_service_mode_python_that_never_serves_starts_no_tracker`

A start of a tracker after that, such as a relaunch after it was killed, is a start of this Python like any other: refused under a run, and under the outside rules unless `background_real` lists it.

??? note "Checked by"
    `tests/test_service_processes.py::test_a_tracker_start_or_relaunch_under_a_run_or_outside_is_decided`

The helpers `multiprocessing` and loky start for themselves, the resource tracker and the forkserver, run with Scrimmage off, and so does a worker the forkserver forks for your code.

??? note "Checked by"
    - `tests/test_service.py::test_a_helpers_exact_command_line_keeps_scrimmage_off`
    - `tests/test_service.py::test_a_teams_spawn_pool_worker_started_from_a_worker_stays_off_and_runs`

Under a run each such start is gated and refused before it is made, so a process with Scrimmage off never holds a run.

??? note "Checked by"
    - `tests/test_service_processes.py::test_a_multiprocessing_process_started_in_a_run_is_refused`
    - `tests/test_service_processes.py::test_a_manager_started_or_sent_to_in_a_run_is_refused`

Listing a program makes every call to it real.

??? note "Checked by"
    - `tests/test_process_gate.py::test_listing_the_program_lets_the_start_run_and_leaves_a_line`
    - `tests/test_process_gate.py::test_a_program_started_without_a_shell_is_named_by_its_own_name`

There is no matching on arguments: `process:kubectl` lets `kubectl delete` through as much as `kubectl get`.

??? note "Checked by"
    - `tests/test_process_gate.py::test_a_program_started_without_a_shell_is_named_by_its_own_name`
    - `tests/test_process_gate.py::test_listing_the_program_lets_the_start_run_and_leaves_a_line`

<!-- context -->
List a program only if every way the agent can call it is safe against the systems the test can reach.

An MCP server over stdio that the agent starts inside a request is such a start too: list it as `process:<command>`, such as `process:npx`, under `real`.

??? note "Checked by"
    `tests/test_service_processes.py::test_an_mcp_stdio_server_started_in_a_run_is_decided_as_its_program`

A server started once, at the service's startup, is started outside any run and needs no entry; its tool calls are gated either way.

??? note "Checked by"
    - `tests/test_service.py::test_mcp_tools_listed_at_startup_are_seen_by_a_run`
    - `tests/test_mcp.py::test_an_unlisted_tool_is_refused_and_never_reaches_the_server`

A request with no run header reaches the app untouched, and so do its calls.

??? note "Checked by"
    - `tests/test_service_gate.py::test_plain_requests_reach_the_app_byte_for_byte`
    - `tests/test_http_gate.py::test_without_a_run_the_gate_passes_the_request_through`
    - `tests/test_tool_gate.py::test_without_a_run_the_gate_calls_the_tool`

Work outside any request, while a run is open, follows the outside rules on [An agent inside a web service](agents/service.md#work-outside-any-request).

??? note "Checked by"
    - `tests/test_threadctx.py::test_an_outside_write_while_a_run_is_open_is_refused_in_every_open_run_and_one_with_none_open_runs`
    - `tests/test_threadctx.py::test_an_outside_read_or_model_call_while_a_run_is_open_passes_with_a_lost_context_notice`

## A fault sends nothing

The fault is decided before mocks and `real` are read, so a fault on a call the test would refuse, such as an unlisted web write, still runs nothing.

??? note "Checked by"
    - `tests/test_decide.py::test_a_fault_wins_over_a_mock`
    - `tests/test_decide.py::test_a_fault_that_fires_comes_before_the_refusal_as_the_decision_order_says`

<!-- context -->
Which faults send nothing, and the tests that check it, are on [Security](security.md#a-fault-sends-nothing).

A faulted model call holds nothing and costs nothing.

??? note "Checked by"
    `tests/test_connection_faults.py::test_a_connection_fault_on_a_model_call_reserves_and_costs_nothing`

## The budget

A test has a budget, $5 unless you change it.
When the runner cannot be reached to check it, the gated call is refused rather than sent.

??? note "Checked by"
    - `tests/test_config.py::test_defaults`
    - `tests/test_config.py::test_the_model_settings_and_their_defaults`
    - `tests/test_security_claims.py::test_the_numbers_on_the_security_page_are_the_codes`
    - `tests/test_http_gate.py::test_an_unreachable_control_server_refuses_the_call`

<!-- context -->
See [The budget](budget.md).

The Scrimmage MCP server adds guards for a coding agent that runs tests: every `test` and `record` call names a `max_cost_usd` the person approves, the server checks the file before any spend, refuses a file with no budget, keeps a ceiling for the session, and runs one spend at a time.

??? note "Checked by"
    - `tests/test_mcp_server.py::test_max_cost_usd_is_required_on_test_and_record`
    - `tests/test_mcp_server.py::test_a_file_cap_above_the_argument_is_refused`
    - `tests/test_mcp_server.py::test_no_budget_is_refused_before_any_run`
    - `tests/test_mcp_server.py::test_the_session_ceiling_refuses_the_call_that_could_pass_it`
    - `tests/test_mcp_server.py::test_a_second_spend_while_one_runs_is_refused`

<!-- context -->
They stop accidents, not a coding agent with a shell; see [Driving Scrimmage from a coding agent](mcp-server.md#the-guards).

## A misspelled tool stops the run

The rule covers every tool a gate reaches: the ones listed under `tools`, and LangChain tools, which need no list.

??? note "Checked by"
    - `tests/test_agents_gate.py::test_function_tools_run_without_a_tools_list`
    - `tests/test_langgraph.py::test_the_same_file_without_a_tools_list_runs_the_same_rows`

If `tools` names a function, a class, a method or a module that does not exist, or a name that is not a function or a method, the run stops as a test mistake.

??? note "Checked by"
    - `tests/test_runner.py::test_a_listed_tool_that_does_not_exist_ends_the_run_as_a_mistake`
    - `tests/test_tool_gate.py::test_a_listed_tool_that_does_not_exist_fails_the_import_and_the_run`
    - `tests/test_scripts.py::test_a_listed_module_that_does_not_exist_stops_a_script`
    - `tests/test_method_tools.py::test_a_class_listed_as_a_tool_is_refused_with_the_form_to_use`
    - `tests/test_method_tools.py::test_a_cached_method_is_refused_as_not_a_method`

<!-- context -->
Otherwise a typo such as `refund_ordr` would leave the real `refund_order` running with no gate.

## What the gates assume

Scrimmage stops ordinary code from running a write through a gated call by accident; what is not gated is on [Limits](limits/calls.md).

??? note "Checked by"
    - `tests/test_runner.py::test_an_unlisted_write_tool_ends_its_run_as_refused`
    - `tests/test_decide.py::test_an_unlisted_unmocked_tool_is_refused`

<!-- context -->
It runs inside your program, so it cannot stop code written to get around it.
Code that deliberately works around a gate, or calls the plain function directly, is outside what it covers.
So a test is not a sandbox.

<!-- context -->
If one stray call to a tool would do real harm, make that tool unreachable from the test environment, with test credentials or a network that cannot reach the real system.

## The init probe

`scrimmage init` reads your code and runs none of it.

??? note "Checked by"
    - `tests/test_init.py::test_the_read_imports_nothing_from_the_folder`
    - `tests/test_init.py::test_without_probe_no_process_starts`

The entry point in a draft is init's guess, and a guess is never run.

??? note "Checked by"
    - `tests/test_init.py::test_a_script_guess_is_written_and_never_probed`
    - `tests/test_init.py::test_a_value_that_is_not_module_function_runs_nothing`

`scrimmage init --probe module:function` runs the function the team names, up to the first model request that offers tools (passing up to 5 that offer none), which is gated and refused before it is sent.

??? note "Checked by"
    - `tests/test_init.py::test_the_probe_finds_tools_sends_nothing_and_runs_no_tool`
    - `tests/test_init.py::test_the_probe_passes_a_request_with_no_tools_and_reads_the_next`
    - `tests/test_init.py::test_a_probe_where_every_request_has_no_tools_stops_at_the_limit_and_says_so`

After any refusal the process ends, so code that catches one runs no further.

??? note "Checked by"
    - `tests/test_init.py::test_an_agent_that_catches_the_refusal_runs_nothing_more`
    - `tests/test_init.py::test_an_agent_that_catches_a_refused_web_write_runs_nothing_more`
    - `tests/test_init.py::test_an_agent_that_catches_a_refused_tool_runs_nothing_more`

<!-- context -->
The probe has no tool list yet, so a plain tool function your code calls before that request runs for real, as an unlisted function does.
Code that runs after a passed request, which got a canned reply, also runs for real.

The command says so every time.

??? note "Checked by"
    `tests/test_init.py::test_the_probe_note_says_what_it_can_run`

<!-- context -->
A program your code starts before that request, or after a passed one, such as a shell, runs for real too, as the probe decides no program start.
See [Drafting a test file](init.md#what-the-probe-can-do).

## Staying out of production

In production you start your agent the usual way, and Scrimmage is never loaded.

??? note "Checked by"
    - `tests/test_bootstrap.py::test_importing_the_sdk_never_switches_gates_on`
    - `tests/test_bootstrap.py::test_without_the_token_nothing_is_imported_or_patched`

<!-- context -->
What switches the SDK on, and the tests that check it, are on [Security](security.md#staying-out-of-production).

The SDK prints that it is active when a test run switches it on.

??? note "Checked by"
    `tests/test_bootstrap.py::test_with_the_token_the_sdk_says_it_is_active`

A child process that joins prints nothing, and the record lists it.

??? note "Checked by"
    - `tests/test_scripts.py::test_a_child_on_the_same_python_prints_nothing_extra`
    - `tests/test_scripts.py::test_a_childs_write_is_refused_and_its_process_is_in_the_record`

## scrimmage.toml runs code

<!-- context -->
`function` names code that runs, so treat `scrimmage.toml` like code.
What that means for a pull request is on [Running Scrimmage in CI](ci.md#scrimmagetoml-runs-code).

## Records

Records stay on your machine and are readable only by you.

??? note "Checked by"
    - `tests/test_runner.py::test_every_record_file_is_owner_only`
    - `tests/test_security_claims.py::test_the_record_root_is_owner_only_even_if_it_was_open`
    - `tests/test_security_audit.py::test_a_watched_run_talks_only_to_loopback_starts_only_its_program_and_never_sends_the_token`

<!-- context -->
What they keep, what is removed from them, and what is not, is on [Security](security.md#records).

## Recording

<!-- context -->
`scrimmage record` writes replies from your real systems into a file meant for git.

It runs only what `scrimmage test` runs: every refusal, the budget and each gate work the same, and a gated write tool without a mock is refused.

??? note "Checked by"
    - `tests/test_record.py::test_a_refusal_in_one_run_stops_the_row_lists_the_call_and_writes_the_earlier_runs`
    - `tests/test_record.py::test_a_budget_stop_writes_nothing_and_keeps_the_existing_file`
    - `tests/test_record.py::test_a_carried_fault_is_never_run_by_record`

Credential, metadata and secret-store requests are never written, values go through the secret patterns and a key-name rule, and every record prints a warning that the mocks can hold customer data.

??? note "Checked by"
    - `tests/test_credentials.py::test_a_credential_request_is_never_saved_inside_a_tool_or_out`
    - `tests/test_record_lines.py::test_secrets_in_a_reply_are_removed_by_the_patterns_and_each_is_listed`
    - `tests/test_record_lines.py::test_string_values_under_secret_like_keys_are_removed_as_a_heuristic`
    - `tests/test_record.py::test_one_baseline_run_and_a_copy_of_the_file_with_the_mocks_added`

<!-- context -->
See [Recording replies](recording.md).
