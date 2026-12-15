"""Tests for the custom REST and GraphQL paginators and the REST request path."""

from __future__ import annotations

import json
import warnings
from datetime import UTC, datetime, timedelta
from typing import ClassVar
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from tap_github.authenticator import GitHubTokenAuthenticator, TokenManager
from tap_github.client import (
    GitHubGraphQLPaginator,
    GitHubRestPaginator,
    GitHubRestStream,
)
from tap_github.repository_streams import (
    DiscussionCommentRepliesStream,
    DiscussionCommentsStream,
    DiscussionsStream,
    PullRequestFilesStream,
    RepositoryStream,
    StargazersGraphqlStream,
)
from tap_github.tap import TapGitHub


def _response(
    json_data=None,
    *,
    next_url: str | None = None,
    request_url: str = "https://api.github.com/test?page=1&per_page=100",
) -> MagicMock:
    response = MagicMock()
    response.json.return_value = json_data if json_data is not None else []
    response.links = {"next": {"url": next_url}} if next_url else {}
    response.request.url = request_url
    return response


def _rest_paginator(**overrides) -> GitHubRestPaginator:
    kwargs = {
        "max_results_limit": None,
        "max_per_page": 100,
        "use_cursor_pagination": False,
        "replication_key": None,
        "use_fake_since_parameter": False,
        "records_jsonpath": "$[*]",
    }
    kwargs.update(overrides)
    return GitHubRestPaginator(**kwargs)


def _tap(config: dict | None = None) -> TapGitHub:
    return TapGitHub(config=config or {"repositories": ["org/repo"]})


def _nested(keys: tuple[str, ...], value: dict) -> dict:
    result = value
    for key in reversed(keys):
        result = {key: result}
    return result


def _graphql_page(
    collection_path: tuple[str, ...],
    records_key: str,
    records: list[dict],
) -> dict:
    collection = {
        "pageInfo": {"hasNextPage_0": True, "endCursor_0": "next"},
        records_key: records,
    }
    return _nested(("data", "repository", *collection_path), collection)


class _TestRestStream(GitHubRestStream):
    name = "test_rest"
    path = "/test"
    schema: ClassVar[dict] = {
        "type": "object",
        "properties": {"id": {"type": "integer"}},
    }
    replication_key = "updated_at"
    use_fake_since_parameter = True


@pytest.mark.parametrize(
    ("current", "next_url", "expected"),
    [
        (None, "https://api.github.com/test?page=2", 2),
        (3, "https://api.github.com/test?per_page=100", 4),
        (3, "https://api.github.com/test?page=8", 8),
    ],
)
def test_rest_page_number_tokens(current, next_url, expected):
    paginator = _rest_paginator()
    paginator._value = current

    assert paginator.get_next(_response(next_url=next_url)) == expected


@pytest.mark.parametrize(
    ("next_url", "expected"),
    [
        ("https://api.github.com/test?after=cursor-2", "cursor-2"),
        ("https://api.github.com/test?page=2", None),
    ],
)
def test_rest_cursor_tokens(next_url, expected):
    paginator = _rest_paginator(use_cursor_pagination=True)

    assert paginator.get_next(_response(next_url=next_url)) == expected


@pytest.mark.parametrize(
    ("json_data", "next_url", "expected"),
    [
        ([{"id": 1}], "next", True),
        ([], "next", False),
        ([{"id": 1}], None, False),
    ],
)
def test_rest_has_more_requires_records_and_a_next_link(
    json_data,
    next_url,
    expected,
):
    paginator = _rest_paginator()

    assert paginator.has_more(_response(json_data, next_url=next_url)) is expected


@pytest.mark.parametrize(
    ("current", "limit", "cursor_mode", "expected"),
    [
        (2, 200, False, False),
        (2, 300, False, True),
        ("cursor", 100, True, True),
    ],
)
def test_rest_max_results_limit(current, limit, cursor_mode, expected):
    paginator = _rest_paginator(
        max_results_limit=limit,
        use_cursor_pagination=cursor_mode,
    )
    paginator._value = current
    response = _response([{"id": 1}], next_url="next")

    assert paginator.has_more(response) is expected


@pytest.mark.parametrize(
    ("record_date", "since", "expected"),
    [
        ("2024-06-01T00:00:00Z", "2025-01-01T00:00:00Z", False),
        ("2025-06-01T00:00:00Z", "2025-01-01T00:00:00Z", True),
        ("2025-06-01T00:00:00Z", None, True),
    ],
)
def test_rest_fake_since_early_exit(record_date, since, expected):
    paginator = _rest_paginator(
        replication_key="starred_at",
        use_fake_since_parameter=True,
    )
    query = "direction=desc"
    if since:
        query = f"fake_since={since}&{query}"
    response = _response(
        [{"starred_at": record_date}],
        next_url="next",
        request_url=f"https://api.github.com/test?{query}",
    )

    assert paginator.has_more(response) is expected


def test_rest_fake_since_supports_commit_timestamp():
    paginator = _rest_paginator(
        replication_key="commit_timestamp",
        use_fake_since_parameter=True,
    )
    response = _response(
        [{"commit": {"committer": {"date": "2024-01-01T00:00:00Z"}}}],
        next_url="next",
        request_url=(
            "https://api.github.com/test?fake_since=2025-01-01T00:00:00Z&direction=desc"
        ),
    )

    assert paginator.has_more(response) is False


def test_rest_has_more_uses_records_jsonpath():
    paginator = _rest_paginator(records_jsonpath="$.items[*]")

    assert paginator.has_more(_response({"items": [{"id": 1}]}, next_url="next"))


def test_graphql_paginator_advances_deepest_cursor():
    paginator = GitHubGraphQLPaginator()
    paginator._value = {
        "nextPageCursor_0": "outer",
        "nextPageCursor_1": "old-inner",
    }
    response = _response(
        {
            "data": {
                "pageInfo": {
                    "hasNextPage_0": False,
                    "endCursor_0": "unused",
                },
                "nested": {
                    "pageInfo": {
                        "hasNextPage_1": True,
                        "endCursor_1": "new-inner",
                    }
                },
            }
        }
    )

    paginator.advance(response)

    assert paginator.current_value == {
        "nextPageCursor_0": "outer",
        "nextPageCursor_1": "new-inner",
    }
    assert paginator.finished is False


def test_graphql_paginator_finishes_without_next_page():
    paginator = GitHubGraphQLPaginator()
    response = _response({"pageInfo": {"hasNextPage_0": False}})

    paginator.advance(response)

    assert paginator.finished is True


def test_rest_stream_passes_explicit_attributes_to_paginator():
    paginator = _TestRestStream(_tap()).get_new_paginator()

    assert isinstance(paginator, GitHubRestPaginator)
    assert paginator._max_results_limit is None
    assert paginator._max_per_page == 100
    assert paginator._use_cursor_pagination is False
    assert paginator._replication_key == "updated_at"
    assert paginator._use_fake_since_parameter is True
    assert paginator._records_jsonpath == "$[*]"
    assert not hasattr(paginator, "stream")


def test_repository_search_limit_is_available_before_path_access():
    stream = RepositoryStream(
        _tap({"searches": [{"name": "taps", "query": "topic:singer-tap"}]})
    )

    paginator = stream.get_new_paginator()

    assert isinstance(paginator, GitHubRestPaginator)
    assert paginator._max_results_limit == 1000
    assert not hasattr(paginator, "stream")


def test_request_records_uses_new_paginator_without_legacy_warning():
    stream = _TestRestStream(_tap())
    first_response = _response(
        [{"id": 1, "updated_at": "2025-01-01T00:00:00Z"}],
        next_url="https://api.github.com/test?page=2&per_page=100",
    )
    second_response = _response([{"id": 2, "updated_at": "2025-01-02T00:00:00Z"}])
    stream._request = MagicMock(side_effect=[first_response, second_response])

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        records = list(stream.request_records(None))

    assert [record["id"] for record in records] == [1, 2]
    assert stream._request.call_count == 2
    second_request = stream._request.call_args_list[1].args[0]
    assert "page=2" in second_request.url
    assert not any("get_next_page_token" in str(item.message) for item in caught)


@pytest.mark.parametrize(
    ("stream_type", "response_json"),
    [
        (
            StargazersGraphqlStream,
            _graphql_page(
                ("stargazers",),
                "edges",
                [
                    {"starred_at": "2026-01-01T00:00:00Z"},
                    {"starred_at": "2024-01-01T00:00:00Z"},
                ],
            ),
        ),
        (
            DiscussionsStream,
            _graphql_page(
                ("discussions",),
                "nodes",
                [
                    {"updated_at": "2026-01-01T00:00:00Z"},
                    {"updated_at": "2024-01-01T00:00:00Z"},
                ],
            ),
        ),
        (
            DiscussionCommentsStream,
            _graphql_page(
                ("discussion", "comments"),
                "nodes",
                [
                    {"created_at": "2024-01-01T00:00:00Z"},
                    {"created_at": "2026-01-01T00:00:00Z"},
                ],
            ),
        ),
        (
            DiscussionCommentRepliesStream,
            _graphql_page(
                ("discussion", "comments"),
                "nodes",
                [
                    {
                        "replies": {
                            "nodes": [
                                {"created_at": "2024-01-01T00:00:00Z"},
                                {"created_at": "2026-01-01T00:00:00Z"},
                            ]
                        }
                    }
                ],
            ),
        ),
    ],
)
def test_graphql_stream_paginators_preserve_incremental_early_exit(
    stream_type,
    response_json,
):
    paginator = stream_type(_tap()).get_new_paginator()
    response = _response(
        response_json,
        request_url=(
            "https://api.github.com/graphql?since=2025-01-01T00%3A00%3A00%2B00%3A00"
        ),
    )

    paginator.advance(response)

    assert paginator.finished is True
    assert type(paginator) is GitHubGraphQLPaginator
    assert not hasattr(paginator, "stream")


# --- REST request path: paging and retries through the SDK's request loop ---

_PR_CONTEXT = {
    "org": "o",
    "repo": "r",
    "repo_id": 1,
    "pull_number": 7,
    "pull_id": 70,
}
_START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _rate_limit_headers(used: int, reset_at: datetime) -> dict[str, str]:
    return {
        "X-RateLimit-Limit": "5000",
        "X-RateLimit-Remaining": str(5000 - used),
        "X-RateLimit-Used": str(used),
        "X-RateLimit-Reset": str(int(reset_at.timestamp())),
        "X-RateLimit-Resource": "core",
    }


def _http_response(
    status: int,
    body: object,
    headers: dict[str, str],
    *,
    next_url: str | None = None,
) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.reason = "OK" if status == 200 else "Forbidden"
    response._content = json.dumps(body).encode()
    response.headers.update({"Content-Type": "application/json", **headers})
    if next_url:
        response.headers["Link"] = f'<{next_url}>; rel="next"'
    response.elapsed = timedelta(0)
    return response


def _rate_limited(reset_at: datetime) -> requests.Response:
    return _http_response(
        403,
        {"message": "API rate limit exceeded for user ID 1."},
        _rate_limit_headers(5000, reset_at),
    )


def _files_page(*names: str, next_url: str | None = None) -> requests.Response:
    return _http_response(
        200,
        [{"filename": name, "sha": name, "status": "modified"} for name in names],
        _rate_limit_headers(10, _START + timedelta(hours=1)),
        next_url=next_url,
    )


class _FakeGitHub:
    """Stands in for `requests.Session.send`, recording each request as sent."""

    def __init__(self, *responses: requests.Response) -> None:
        self._responses = list(responses)
        self.sent: list[tuple[str, str | None]] = []

    def send(self, request: requests.PreparedRequest, **_: object):
        # The SDK re-sends the same PreparedRequest on retry, so capture the
        # Authorization header now, not after the run.
        self.sent.append((request.url or "", request.headers.get("Authorization")))
        response = self._responses.pop(0)
        response.request = request
        response.url = request.url or ""
        return response


@pytest.fixture
def offline(monkeypatch):
    """No env tokens, no token validation calls, no real sleeps, a frozen clock.

    `time.sleep` in the authenticator advances the clock; backoff's own
    retry sleep is recorded and skipped.
    """
    clock = {"now": _START}

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["now"] if tz is None else clock["now"].astimezone(tz)

    def advance(seconds: float) -> None:
        clock["now"] += timedelta(seconds=seconds)

    auth_sleep = MagicMock(side_effect=advance)
    with (
        patch.object(GitHubTokenAuthenticator, "get_env", return_value={}),
        patch.object(TokenManager, "is_valid_token", return_value=True),
        patch("tap_github.authenticator.datetime", FakeDatetime),
        patch("tap_github.authenticator.time") as auth_time,
        patch("backoff._sync.time"),
    ):
        auth_time.sleep = auth_sleep
        yield auth_sleep


def _pr_files_stream(fake: _FakeGitHub, **config) -> PullRequestFilesStream:
    stream = PullRequestFilesStream(_tap({"repositories": ["o/r"], **config}))
    stream.requests_session.send = fake.send  # type: ignore[method-assign]
    return stream


def test_pull_request_files_stream_uses_rest_paginator():
    paginator = PullRequestFilesStream(_tap()).get_new_paginator()

    assert type(paginator) is GitHubRestPaginator
    assert paginator._records_jsonpath == "$[*]"
    assert paginator._replication_key is None
    assert paginator._use_cursor_pagination is False
    assert paginator._use_fake_since_parameter is False


def test_pull_request_files_stream_pages_with_rest_paginator(offline):
    fake = _FakeGitHub(
        _files_page(
            "a.py",
            next_url="https://api.github.com/repos/o/r/pulls/7/files?page=2",
        ),
        _files_page("b.py"),
    )
    stream = _pr_files_stream(fake)

    records = list(stream.request_records(_PR_CONTEXT))

    assert [record["filename"] for record in records] == ["a.py", "b.py"]
    first, second = (urlparse(url) for url, _ in fake.sent)
    assert first.path == second.path == "/repos/o/r/pulls/7/files"
    assert parse_qs(first.query) == {"per_page": ["100"]}
    assert parse_qs(second.query) == {"per_page": ["100"], "page": ["2"]}


def test_rate_limit_403_rotates_token_once_and_retries(offline):
    """One retry path: validate_response records the 403, backoff_handler rotates."""
    fake = _FakeGitHub(
        _rate_limited(_START + timedelta(hours=1)),
        _files_page("a.py"),
    )
    stream = _pr_files_stream(
        fake, auth_token="token-a", additional_auth_tokens=["token-b"]
    )
    with patch.object(
        GitHubTokenAuthenticator,
        "get_next_auth_token",
        autospec=True,
        side_effect=GitHubTokenAuthenticator.get_next_auth_token,
    ) as rotate:
        records = list(stream.request_records(_PR_CONTEXT))

    assert [record["filename"] for record in records] == ["a.py"]
    (_, first_auth), (_, second_auth) = fake.sent
    assert {first_auth, second_auth} == {"token token-a", "token token-b"}
    rotate.assert_called_once()
    # The 403's headers were recorded on the token that failed.
    exhausted = next(
        tm
        for pool in stream.authenticator.token_managers.values()
        for tm in pool
        if f"token {tm.token}" == first_auth
    )
    assert exhausted.rate_limit_remaining == 0
    assert not exhausted.has_calls_remaining()
    offline.assert_not_called()


def test_rate_limit_403_with_one_token_waits_for_its_reset(offline):
    """xflow: the only token is spent, so wait for the reset the 403 reported."""
    fake = _FakeGitHub(
        _rate_limited(_START + timedelta(seconds=120)),
        _files_page("a.py"),
    )
    stream = _pr_files_stream(fake, auth_token="token-a")

    records = list(stream.request_records(_PR_CONTEXT))

    assert [record["filename"] for record in records] == ["a.py"]
    assert [auth for _, auth in fake.sent] == ["token token-a", "token token-a"]
    offline.assert_called_once_with(125)
