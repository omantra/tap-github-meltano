"""Single-object REST endpoints must select the whole response with ``$``.

jsonpath-ng 1.18.0 makes ``$[*]`` on a JSON object yield the object's values, so a
stream left on the default emitted each value as a record and singer-sdk failed with
``TypeError: 'str' object does not support item assignment``. Older jsonpath-ng
yielded nothing and ``parse_response`` fell back to the whole object, which hid the
mismatch. Asserting the selection itself fails on either version if a stream regresses.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from singer_sdk.helpers.jsonpath import extract_jsonpath

from tap_github.organization_streams import OrganizationStream, TeamRolesStream
from tap_github.repository_streams import (
    CommunityProfileStream,
    ReadmeStream,
    RepositoryStream,
)
from tap_github.user_streams import UserStream

SINGLE_OBJECT = {"login": "octocat", "id": 1, "node_id": "MDQ6VXNlcjE="}


def _records_jsonpath(stream_class: type, config: dict) -> str:
    """The stream's ``records_jsonpath`` without building a tap: a class attribute, or
    the base class's property evaluated against *config*."""
    for klass in stream_class.__mro__:
        attr = klass.__dict__.get("records_jsonpath")
        if isinstance(attr, property):
            return attr.fget(SimpleNamespace(config=config))  # type: ignore[misc]
        if attr is not None:
            return attr
    raise AssertionError(f"{stream_class.__name__} has no records_jsonpath")


@pytest.mark.noconfig
@pytest.mark.parametrize(
    "stream_class",
    [
        OrganizationStream,
        TeamRolesStream,
        ReadmeStream,
        CommunityProfileStream,
        UserStream,
    ],
)
def test_single_object_stream_selects_whole_response(stream_class: type) -> None:
    path = _records_jsonpath(stream_class, {})
    assert list(extract_jsonpath(path, input=SINGLE_OBJECT)) == [SINGLE_OBJECT]


@pytest.mark.noconfig
@pytest.mark.parametrize(
    ("config", "response", "expected"),
    [
        # /repos/{org}/{repo} returns one object.
        ({"repositories": ["o/r"]}, SINGLE_OBJECT, [SINGLE_OBJECT]),
        # /orgs/{org}/repos returns a list.
        ({"organizations": ["o"]}, [SINGLE_OBJECT], [SINGLE_OBJECT]),
        # /search/repositories wraps the list in "items".
        (
            {"searches": [{"name": "s", "query": "q"}]},
            {"items": [SINGLE_OBJECT]},
            [SINGLE_OBJECT],
        ),
    ],
)
def test_repository_stream_jsonpath_per_mode(
    config: dict, response: object, expected: list
) -> None:
    path = _records_jsonpath(RepositoryStream, config)
    assert list(extract_jsonpath(path, input=response)) == expected
