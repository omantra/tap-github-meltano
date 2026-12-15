# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

`tap-github` is a [Singer](https://www.singer.io/) tap for the GitHub API, built with the [Meltano Singer SDK](https://sdk.meltano.com/). It extracts data from GitHub's REST and GraphQL APIs and emits Singer-format records for downstream loaders.

### Branch model (xflow fork)

This is xflow's fork of `MeltanoLabs/tap-github`. Two long-lived branches:

- **`main`** — a *pristine read-only mirror* of `MeltanoLabs/tap-github` `main`. Never commit xflow work here. Re-sync with `git fetch upstream && git checkout main && git merge --ff-only upstream/main` (the `upstream` remote points at `github.com/MeltanoLabs/tap-github`).
- **`xflow_dev`** — `main` plus xflow's enhancements. This is the working branch.

`xflow_dev` now includes upstream v1.31.0, merged with a merge commit (not squashed) so the next sync starts from there.

To sync with a newer upstream:

1. Fast-forward `main` from upstream (command above) and push it to `origin`.
2. Create a story branch from `xflow_dev` and run `git merge --no-ff origin/main` on it.
3. Resolve conflicts keeping the xflow enhancements listed below, and regenerate the lockfile with `uv lock` rather than merging `uv.lock` by hand.
4. Open a PR into `xflow_dev` and merge it with a **merge commit**. A squash or rebase merge would drop the merge base, and the next sync would hit the same conflicts again.

The older `develop` / `task/meltano_4.x` branches shadowed MeltanoLabs' own `develop` and are no longer used.

**xflow enhancements layered on top of upstream** (code in `authenticator.py` / `client.py` / `repository_streams.py`, plus test-side additions under `tests/`):

- **Rate-limit wait + retry**: when every candidate token is exhausted, `get_next_auth_token()` sleeps until the earliest reset among the *candidates* (see Authentication below) instead of erroring; on a primary rate-limit 403, `client.py`'s `validate_response` records the exhausted token's limit and reset time before raising `RetriableAPIError`, and `backoff_handler` (called by the SDK's `request_decorator`) rotates the token once per retry.
- **`PullRequestFilesStream`** (`pulls/{pull_number}/files`) and `pull_number` on `ReviewCommentsStream` (parsed from `pull_request_url`).
- **Single-object jsonpath regression test**: endpoints returning one object (not a list) must declare `records_jsonpath = "$"`, because jsonpath-ng 1.18 makes `$[*]` on an object yield its values. xflow fixed this first; upstream adopted the same `$` selection in v1.31.0 (#617), so the stream code is now upstream's. xflow keeps the offline regression test `tests/test_single_object_jsonpath.py`, which covers `OrganizationStream`, `TeamRolesStream`, `ReadmeStream`, `CommunityProfileStream`, `UserStream` and `RepositoryStream` (per config mode).
- **GraphQL error filter** (`tests/__init__.py`): `requests-cache` refuses to cache a GraphQL response carrying `errors`, since GitHub answers those with HTTP 200.
- **Upstream's scheduled lockfile refresh is disabled here**: the `refresh` job in `.github/workflows/refresh-lockfile.yml` runs only in `MeltanoLabs/tap-github` (like release.yml's publish guard), because dependabot already proposes bumps in this fork and a PR opened with `GITHUB_TOKEN` would never run the required CI checks.

OAuth tokens are not handled specially — GitHub accepts them with the same `token`/`Bearer` header as PATs and this fork doesn't refresh them, so pass them via `auth_token` / `additional_auth_tokens` like any other token.

## Commands

The project uses **uv** (not poetry) and a **hatchling/hatch-vcs** build backend. Tests live in the top-level `tests/` directory.

```bash
uv sync                              # set up dev environment
uv run pytest                        # run the full test suite
uv run pytest tests/test_core.py::test_name   # run a single test
uv run pytest -m repo_list           # markers: noconfig, repo_list, username_list
uv run tap-github --help             # exercise the CLI directly
uv run tap-github --config config.json --discover > catalog.json
uv run ruff check tap_github/        # lint  (uv run ruff format — format)
uv run mypy tap_github               # type check
pre-commit run --all-files           # ruff lint + ruff-format + file hygiene
uvx --with tox-uv --with tox-gh tox  # type (mypy + ty) + tests across py3.12–3.13 (tox config is in pyproject.toml)
```

tox is not a project dependency, so `uv run tox` does not work; run it with `uvx` as above. Its envs install from `uv.lock` through tox-uv's `uv-venv-lock-runner` (`uv sync --locked` plus the `dependency_groups`), so a checker (ty, mypy) changes version only when `uv.lock` does, and a stale lock fails the run. ruff is pinned in the `lint` dependency group so `uv run ruff` works; keep that pin in step with the `ruff-pre-commit` rev in `.pre-commit-config.yaml`.

Tests require GitHub auth tokens via env vars (any `GITHUB_TOKEN*`) or `.secrets/`. Without a token, the API rate limit is very low and tests will fail on 403s. `requests-cache` (dev dep) caches API responses to speed up repeated test runs. Tests marked `noconfig` run without config.

### The live suite is a local gate, not a CI one (xflow)

CI runs only `type` (mypy + ty, at the versions locked in `uv.lock`) and the `noconfig` discovery test. A cold-cache run of the **full** suite costs ~1600 GitHub API requests, but `secrets.GITHUB_TOKEN` is capped at 1,000/hour per repository, so CI cannot finish it — it exhausts the quota and then sleeps in the workflow's retry step. Run it locally before tagging a release:

```bash
GITHUB_TOKEN=<a PAT with 5,000/hr>  uv run pytest       # ~1600 requests, ~70 min
```

Notes on cost and targets, all measured:

- Live-test targets are env-overridable: `TAP_GITHUB_TEST_REPOS`, `_ORGS`, `_USERNAMES`, `_USER_IDS` (comma-separated; upstream's values are the fallbacks). `.env` points them at this repo.
- Cost is dominated by the nine child streams that fetch **per parent record** (`sub_issues`, `issue_dependencies_*`, `issue_field_values`, `pull_request_{commits,diffs,files}`, `reviews`, `review_comment_reactions`), so it scales with issue/PR count, not date range. Targeting a small repo cut a run from ~5000 to ~1600 requests.
- `start_date` is already *today* in the fixtures, and 33 of 52 repo-mode streams have no replication key while 5 more set `use_fake_since_parameter` (paging everything and filtering client-side). Widening it only adds cost.
- `tests/conftest.py` offers `TAP_GITHUB_TEST_PER_PAGE` / `TAP_GITHUB_TEST_MAX_RESULTS` pagination caps, but they save only ~6% and break `test_get_a_user_in_user_usernames_mode`, which asserts >150 records on purpose. Not a useful lever.
- Extra PATs from the *same* account add no headroom: GitHub's primary rate limit is per user, not per token.
- GitHub answers a failed **GraphQL** query with HTTP 200 and the failure in the body, so `requests-cache` would store it and replay a one-off server error for the full 24h expiry — a flake that no amount of re-running clears. `tests/__init__.py` passes a `filter_fn` that refuses to cache any GraphQL response carrying `errors`. If you ever see a test failing identically on every run with `CachedResponse` in the traceback, suspect a poisoned cache entry and delete `.cache/api_calls_tests_cache.sqlite`.
- Three tests dominate (`test_last_state_message_is_valid` and the two `test_get_a_repository_in_repo_list_mode` cases). They are pinned to `repo_list_2` — MeltanoLabs repos with deliberate case typos, validated against hard-coded repo IDs — so the target env vars do not affect them.

## Architecture

**Config-mode → stream selection.** A run must specify exactly one "path" config key. `tap.py`'s `discover_streams()` reads the config, then `streams.py`'s `Streams` enum maps each valid query key to the set of stream classes it enables:

- **Repository modes**: `repositories`, `organizations`, `searches` → `REPOSITORY` streams
- **User modes**: `user_usernames`, `user_ids` → `USERS` streams
- **Org mode**: `organizations` → also enables `ORGANIZATIONS` streams

If you add a stream, you must register its class in the appropriate `Streams` enum entry, or it will never be discovered.

**Stream base classes** live in `client.py`:

- `GitHubRestStream` — base for all REST streams. Handles page/cursor pagination (`use_cursor_pagination`), the `since` parameter, `MAX_PER_PAGE`/`MAX_RESULTS_LIMIT`, `tolerated_http_errors`, and rate-limit-aware request sending that retries through the SDK request decorator, `backoff_handler` and `backoff_max_tries`. Pagination goes through `get_new_paginator()` (which replaced `get_next_page_token`), returning a `GitHubRestPaginator`. The paginator now owns the `use_fake_since_parameter` workaround for endpoints missing `since`: it stops paging client-side once records pass the replication cutoff. The stream still sets the `fake_since`/`direction` request parameters.
- `GitHubGraphqlStream` — GraphQL streams (e.g. stargazers); `get_new_paginator()` returns a GraphQL paginator that honours `pagination_cutoff_jsonpath`.
- `GitHubDiffStream` — streams that fetch `.diff` output.

**Stream definitions** are grouped by domain, one large module each:

- `repository_streams.py` (~4000 lines) — the bulk of streams (issues, PRs, commits, releases, traffic, workflows, …)
- `organization_streams.py` — orgs, teams, projects, members
- `user_streams.py` — users, starred, contributed-to

**Parent-child streams** are the core pattern. Most streams declare `parent_stream_type = RepositoryStream` (or similar) and `state_partitioning_keys = ["repo", "org"]`. The parent's `get_child_context()` passes identifiers down; the child's `partitions` / `path` consume them. When adding a stream that depends on repo/org/PR/etc. context, follow this pattern rather than re-fetching parents. `skip_parent_streams` config lets parents be queried-but-not-emitted when only children are selected.

**Authentication** (`authenticator.py`) supports a pool of credentials that rotate on rate-limit exhaustion. The authenticator is **decoupled from the stream** — `GitHubTokenAuthenticator.__init__` takes explicit kwargs, built from stream config in the `from_stream` classmethod (add new auth config there, not via `self.config`). `prepare_tokens()` returns an **org-keyed dict** `dict[str | None, list[TokenManager]]`: app keys (`org_auth_app_keys`) and personal tokens (`org_auth_tokens`, org-specific PATs) can be org-scoped, while `auth_token` / `additional_auth_tokens` / `GITHUB_TOKEN*` are org-agnostic and stored under the `None` key. `set_organization()` switches the active token when a stream's context carries an `org`. `_candidate_token_managers()` returns the pool usable for the current org: if the org has its own pool, *only* that pool (installation and fine-grained tokens are org-scoped, so another org's token would give misleading 404s); otherwise the `None` pool, then other orgs' pools. `get_next_auth_token()` walks those candidates, and the xflow wait uses the same list, so it waits for the earliest reset within the current org's pool rather than another pool's. `TokenManager` subclasses: `PersonalTokenManager` (PATs — and OAuth tokens — from `auth_token` / `additional_auth_tokens` / any `GITHUB_TOKEN*` env var) and `AppTokenManager` (GitHub Apps — mint short-lived JWTs, refresh before `expiry_time_buffer`). Each manager tracks its own rate-limit state; `has_calls_remaining()` honors `rate_limit_buffer` and logs a warning, once per reset time, naming the masked token and when it is expected to reset. When all candidates are exhausted the authenticator waits until the earliest reset (xflow).

**Scraping** (`scraping.py`) handles data GitHub exposes only in HTML (not the API), e.g. dependents / used-by counts, via BeautifulSoup. Used by `ExtraMetricsStream`, `DependentsStream`.

## Conventions

- Ruff governs lint + format (config in `pyproject.toml`, broad rule set incl. `ANN` annotations — relaxed for tests). Run `pre-commit` before committing.
- Target Python 3.12 (`requires-python = ">=3.12"`; CI tests 3.12 and 3.13, and `.python-version` pins the dev default to 3.12). Use PEP 604 (`X | None`, not `Optional[X]`). Type-only imports go under `if TYPE_CHECKING:` — but keep runtime-used imports (e.g. `requests`) at module level. `from __future__ import annotations` is no longer required for these, but the existing modules all carry it — keep it when editing them for consistency.
- Schemas are declared inline with the SDK's `singer_sdk.typing as th` helpers; reusable object fragments live in `schema_objects.py`.
- `traffic_*` streams require **write** access to the repo (GitHub API constraint), so they are not always usable.
