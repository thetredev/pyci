# PyCI

A CI/CD system powered by native Python. The runner and the user's pipeline are both
applications built on the same `pyci` framework.

## User pipeline

Put a `ci.py` at the repository root and subscribe to lifecycle events:

```python
import pyci
from pyci import EventType


@pyci.on(EventType.TEST)
def test(ctx, event): ...
```

Events fire in order: `job_started`, `build`, `test`, `publish`, then `job_finished`
(always, with `status` in its payload). The first failing handler stops the job.

## Runner

```sh
uv run pyci-runner register --name pyci --url <git-url> --branch main
uv run pyci-runner run
```

`config.toml` follows GitLab Runner's layout: `concurrent`, `check_interval`, `builds_dir`
and one `[[runners]]` entry per watched repository. The runner polls each branch and starts
a job for every new commit. Logs land in `builds/<runner>/<commit>/job.log`.

## Development

```sh
uv sync
uv run pytest          # includes coverage
uv run ruff check . && uv run ruff format --check .
uv run ty check
```
