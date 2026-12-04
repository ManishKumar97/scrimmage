# Configuration

One `scrimmage.toml` describes one agent and its tests.
Its keys are on these pages, one page for each table.

| Page | What it lists |
|---|---|
| [The file](reference/config/index.md) | The file's layout, the editor schema and `${NAME}`. |
| [The agent table](reference/config/agent.md) | Every key of `[agent]`: what runs, its tools, the budget, prices and a service. |
| [The test table](reference/config/test.md) | Every key of `[[test]]`. |
| [The mock table](reference/config/mock.md) | Every key of `[[test.mock]]`, mocks that match arguments, and mocks that miss. |
| [The fault table](reference/config/fault.md) | Every key of `[[test.fault]]`. |
| [The service keys](reference/config/service.md) | Every key that goes with `service`. |
| [Placeholders and service settings](reference/config/placeholders.md) | `{question}`, `{session}`, `{port}` and a service Scrimmage starts. |
| [Faults](reference/faults.md) | Every value of `do`, by kind of call. |
| [Labels](reference/labels.md) | Every label a mock, a fault or `real` can name. |
