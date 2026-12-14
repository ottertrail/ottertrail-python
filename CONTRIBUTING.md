# Contributing

## Setup

You need [uv](https://docs.astral.sh/uv/) 0.13.12 or later. It installs a Python version that the package supports if you have none, and the tools at the versions in `uv.lock`.

```sh
uv sync                     # make .venv
uv run ruff format --check  # format
uv run ruff check           # lint
uv run mypy                 # type check
uv run pytest               # tests
uv build                    # build dist/
```

To use another Python version, add `--python`, for example `uv run --python 3.11 pytest`. CI tests every supported version.

## The API client

The methods of `Ottertrail` are generated. `scripts/generate_api.py` reads `tests/openapi.json`, the API's OpenAPI file, and writes `src/ottertrail/_api.py`. Do not edit `_api.py` by hand. The code that sends requests is in `src/ottertrail/_client.py`.

To follow a newer version of the API, copy its OpenAPI file, then make the methods again:

```sh
curl -fsSL https://ottertrail.dev/openapi.json -o tests/openapi.json
uv run python scripts/generate_api.py
uv run pytest
```

`tests/test_api_contract.py` fails when `_api.py` does not match `tests/openapi.json`, when an operation has no method, or when a method sends the wrong HTTP method or path.

## Commits

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/), for example `feat: add track()` or `fix: trim tabs in user IDs`.

## Releasing

Versions follow [semantic versioning](https://semver.org/) and use [PEP 440](https://peps.python.org/pep-0440/) syntax. Write pre-releases as `0.2.0b1` or `0.2.0rc1`, not `0.2.0-beta.1`. The GitHub releases are the changelog: there is no `CHANGELOG.md`.

1. Set the version with `uv version 0.2.0`. It changes `pyproject.toml` and `uv.lock`. Commit only these, as `chore: release 0.2.0`.
2. Push the commit to `main`.
3. Wait until CI passes on that commit.
4. Push the tag: `git tag v0.2.0 && git push origin v0.2.0`.

The release workflow checks that the tag is `v` followed by the version. It tests and builds the package, publishes it to PyPI with trusted publishing and attestations, and creates a GitHub release with generated notes. A pre-release or development version, such as `0.2.0b1`, is marked as a prerelease on GitHub. pip installs it only when asked to, with `--pre` or the exact version.

A version that PyPI has already, such as one published by hand, is not published again: the workflow only creates its GitHub release. So a run that failed after publishing can run again.
