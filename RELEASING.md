# Releasing Scrimmage

This note is for maintainers.
A release is a tag push.
The workflow in `.github/workflows/release.yml` does the rest.
No API token is stored anywhere.
Uploads use PyPI trusted publishing.

## Steps

1. Bump `version` in `packages/scrimmage/pyproject.toml` in a pull request, and merge it.
   For a final version, the same pull request writes `docs/changelog.md` by hand and gives its "unreleased" heading the release date.
   A release candidate does not touch `docs/changelog.md`.
2. Run the checks in "Before you tag" below.
3. An admin tags the commit on main with `v<version>`, for example `v0.1.0rc1`.
   The commit is the tip of main after the last pull request for the release has merged and its CI is green.
   It must already hold the bumped version, because the build job fails when the tag is not `v` plus the built version.
   The ruleset named "release tags: owner only" allows only the release owner to push a `v*` tag.
4. The build job fails unless the tagged commit is on main.
5. The build job fails unless the wheel and the sdist are stamped with the tagged commit and `dirty` is `false`.
   The build writes that stamp from git, so it names the commit every record from that release will report.
6. The build job fails unless the tag is exactly `v` plus the built version.
7. The `check` job runs `twine check --strict` on the built files, in a job that cannot change them.
8. The `testpypi` job publishes to TestPyPI with no approval.
9. For a final version such as `v0.1.0`, the `pypi` job then waits for approval of the `pypi` environment.
   It publishes to PyPI after the approval.
10. A release candidate such as `v0.1.0rc1` stops after TestPyPI.
    The `pypi` job is skipped.

## The version rule

The version must be `X.Y.Z` or `X.Y.ZrcN`, with plain digits.
Any other spelling fails the build job before anything is uploaded.
That includes `0.1.0c1`, `0.1.0a1`, `0.1.0b1`, `0.1.0.dev0` and `0.1.0-rc1`.
The build job sets `prerelease` from the version, and the `pypi` job runs only when it is `false`.

## Before you tag

Run these in order.

1. Rerun the benchmark on the commit you mean to release, on an otherwise idle machine, with `uv run python tests/benchmark.py`.
   Update `docs/benchmarks.md` with the new figures, and with the commit, date, machine, load average and library versions it lists at the top.
   Merge that page; its commit is the one you will tag.
   A docs-only merge does not change what was measured, so the benchmark is not rerun for it.
2. The "Newest releases" and "Next releases" workflows must be green on the commit you will tag.
   If they have not run on it, start each by hand with `workflow_dispatch` from the Actions page, and wait for it.
3. Start the "Kind" workflow by hand with `workflow_dispatch` on the commit you will tag, and wait for it to go green.
   It no longer runs on each push to main, so a run from the weekly schedule may be days old.
4. Run the real-model check of the example pages once, with `OPENAI_API_KEY` set:
   `SCRIMMAGE_REAL=1 uv run pytest -n 0 -s tests/test_docs_examples_real.py`.
   It calls real models and costs about 3 cents.
   It spends, so it needs the release owner's OK first.
   `tests/README.md` has the details.

## Release notes

The release owner decides where release notes go, for example a GitHub Release on the tag.
This file does not set a process for them.

## Why a release candidate comes first

A version number can never be reused on PyPI or on TestPyPI, even after a delete.
A failed first upload burns the number.
So the first run of a new workflow uses an rc tag, and a retry uses the next rc.
The final version is tagged only after an rc has passed.

## Widening a tested range

A gate's `TESTED` range says which minor versions of its library it was tested with.
A library newer than the range gets a notice, and the daily newest-release job fails.
The next-release job warns earlier, from a pre-release or the default branch.
Widen a range only after the steps below, never to make a red job green.

1. Run the gate tests against the new version, with no change to the code:
   `uv run --with httpx==0.29.0 pytest $(python3 tools/gate_tests.py --without-range)`.
   Use the library's own name and the exact new version.
   Leave out `tests/test_tested_range.py`: it fails on purpose until `TESTED` is widened.
   For a pre-release, add `--prerelease explicit` to `uv run`.
   The daily next-release job runs each library's default branch the same way, one leg per library.
2. Read the library's release notes against what the gate replaces.
   For the web gate that is `Client._send_single_request` and the stream types.
   A renamed or reordered argument can pass a test and still break the gate in a team's agent.
3. Fix the gate if a test or the notes show a break.
   Change `TESTED` only once the tests pass.
4. Change the row in the "Tested versions" table in `docs/limits/calls.md`.
   `tests/test_library_watch.py` fails until the table matches every `TESTED` range.
5. Name the version and the notes you read in the pull request.

The httpx 0.29 change, pull request 208, is the worked example.

## Verifying the attestation

The upload action signs each file with Sigstore, and the index serves the signature as a provenance file.
To verify a file, download it and its provenance, then check both against this repository.
Set `f` to the wheel or the sdist name.
For a PyPI release, set `host` to `pypi.org`.

```bash
host=test.pypi.org
v=0.1.0rc1
f=scrimmage-$v-py3-none-any.whl
url=$(curl -sSf "https://$host/pypi/scrimmage/$v/json" | python3 -I -c 'import json,sys; print(next(u["url"] for u in json.load(sys.stdin)["urls"] if u["filename"]==sys.argv[1]))' "$f")
curl -sSf -o "$f" "$url"
curl -sSf -o "$f.provenance" "https://$host/integrity/scrimmage/$v/$f/provenance"
uvx pypi-attestations@0.0.31 verify pypi --repository https://github.com/ManishKumar97/scrimmage --provenance-file "$f.provenance" "$f"
```

The download builds and installs nothing, so no code from the index runs before the check.
It prints `OK:` and the file name when a workflow in this repository signed the file.
It fails when the file was changed after the upload, or when another repository signed it.
The index accepts uploads only from `release.yml`, through the trusted publisher set on each index.
The signature says who uploaded the file, not which commit it was built from.
The reproducible build covers that: a local build of the tagged commit gives the same bytes.
