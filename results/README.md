# Results

These folders hold what Scrimmage recorded when it ran against agents written by other teams.
Each folder is read through a page of the docs site, which says what the files show and what they do not.
This file holds no numbers, so a number lives in one place only.

| Folder | What it holds | Page |
|---|---|---|
| `cs-demo/` | The config, the adapter and the records of the OpenAI customer service demo | [OpenAI customer service demo](https://manishkumar97.github.io/scrimmage/real-runs/cs-demo/) |
| `deep-agents/` | The configs, the adapter and the records of two runs of LangChain Deep Agents | [LangChain Deep Agents](https://manishkumar97.github.io/scrimmage/real-runs/deep-agents/) |

Each folder holds:

- the `scrimmage.toml` as it ran, with the comment lines the page lists changed;
- the adapter, a small Python file that calls the agent as its users do;
- `records/<folder>/`, with one `run-*.jsonl` and one `run-*.log` per run, and a `result.json`;
- `blobs/` inside a records folder, only for the runs a page cites.

To replay a run, from a clone of this repository:

```sh
pip install scrimmage
scrimmage show results/cs-demo/records/20261201T080640Z-911b8f --run run-123530cf3b09
```

`export.py` made the records here from the private folders a test wrote.
It changes the paths of the machine that ran the test and the machine's host name, and nothing else.
`count.py` recounts every number on the pages from these files, with the standard library only.
`THIRD-PARTY.md` names the projects whose text is inside the records, and their licenses.
