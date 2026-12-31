# Run in CI

`scrimmage test` returns 1 when a test fails, so it fails the build like any other test command.
Save the folder `scrimmage-runs` to look at a failed run later.

## GitHub Actions

```yaml
name: agent tests
on: pull_request

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: actions/setup-python@v7
        with:
          python-version: "3.13"
      - run: pip install -r requirements.txt scrimmage
      - run: scrimmage test
        env:
          OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
      - uses: actions/upload-artifact@v7
        if: failure()
        with:
          name: scrimmage-runs
          path: scrimmage-runs
```

## Other CI systems

GitLab, Jenkins, CircleCI and Azure Pipelines can show a JUnit report:

```bash
scrimmage test --junit-xml reports/scrimmage.xml
```

## Look at a failed run

Download the folder, then name the test:

```bash
scrimmage show refund-order --dir Downloads/scrimmage-runs
```
