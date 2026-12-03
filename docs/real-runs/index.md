# Real runs

These pages record what Scrimmage found when we ran it against agents other teams wrote.
They are written so that you can check every number without asking us.

Each page gives:

- the agent's commit, and its license;
- the Scrimmage build that ran, and where that build comes from;
- the `scrimmage.toml` as it ran, with every changed line listed;
- the table of rows, with the 95% range of each pass rate;
- how we counted, with a script that does not import Scrimmage;
- what each finding turned out to be, including the ones that were Scrimmage's own bugs;
- a `scrimmage show` command for each cited run, which works from a clone of the repository at no cost and calls no model;
- what the page does not show.

The records are in [`results/`](https://github.com/ManishKumar97/scrimmage/tree/main/results) in the repository.
Each page names the folder it reads.

| Page | The agent | What we did |
|---|---|---|
| [OpenAI customer service demo](cs-demo.md) | OpenAI's airline customer service agents demo | Made its trip lookup and other reads fail, with its write tools mocked |
| [LangChain Deep Agents](deep-agents.md) | The default agent of the Deep Agents library | Replaced its first file read with the library's own not-found text |
| [tau2-bench airline](tau-bench.md) | Three strong models as the agent of Sierra Research's airline tasks | Made the reservation read time out, once or on every call |

## How to replay a run

From a clone of the repository, with Scrimmage installed:

```sh
pip install scrimmage
scrimmage show results/cs-demo/records/20261201T080640Z-911b8f --run run-123530cf3b09
```

`scrimmage show` reads the files and calls no model.
It prints the run's calls in order, what each call got, the answer, and the findings the build that ran the test wrote.
[Reading a finished test](../show.md) says what each column means.

## What these pages are not

- They are not a ranking of models or of agents.
  Each row is five runs or fewer, and a row's range says how little that shows.
- They are not reports to the teams that wrote the agents.
- Every finding is a record of what an agent did in our test, with our mocks and our faults, and each page says which.
