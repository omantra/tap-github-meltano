"""Offline tests for the CSS selectors and parsing in ``tap_github.scraping``."""

from __future__ import annotations

import logging

import pytest
import requests

from tap_github import scraping
from tap_github.scraping import (
    parse_counter,
    parse_int,
    scrape_dependents,
    scrape_metrics,
)

pytestmark = pytest.mark.noconfig

LOGGER = logging.getLogger("test_scraping")


def _response(html: str, url: str = "https://github.com/o/r/network/dependents"):
    response = requests.Response()
    response.url = url
    response._content = html.encode()
    response.status_code = 200
    return response


def _repo_row(name: str, stars: str, forks: str) -> str:
    return f"""
    <div class="Box-row">
      <a data-hovercard-type="repository" href="/{name}">{name}</a>
      <span><svg class="octicon octicon-star"></svg> {stars}</span>
      <span><svg class="octicon octicon-repo-forked"></svg> {forks}</span>
    </div>
    """


# scrape_dependents prefixes the host to every link, so a bare page URL would be
# mangled; a one-entry package menu is the realistic way to reach a single page.
SINGLE_PACKAGE_MENU = (
    '<a class="select-menu-item" href="o/r/network/dependents">Package</a>'
)

PAGE_1 = f"""
<html><body>
  {_repo_row("a/one", "1,808", "5")}
  {_repo_row("b/two", "12", "3+")}
  <div class="paginate-container">
    <a href="https://github.com/o/r/network/dependents?page=2">Next</a>
  </div>
</body></html>
"""

PAGE_2 = f"""
<html><body>
  {_repo_row("c/three", "7", "0")}
  <div class="paginate-container"><span>Next</span></div>
</body></html>
"""


class FakeWeb(list):
    """List of fetched URLs, plus the canned ``pages`` served by the fake."""

    def __init__(self) -> None:
        super().__init__()
        self.pages: dict[str, str] = {}


@pytest.fixture
def fake_web(monkeypatch: pytest.MonkeyPatch) -> FakeWeb:
    """Serve canned pages from ``requests.Session.get``; return the fetched URLs."""
    fetched = FakeWeb()
    pages = fetched.pages

    def fake_get(self, url: str, **kwargs):
        fetched.append(url)
        return _response(pages[url], url)

    monkeypatch.setattr(requests.Session, "get", fake_get)
    monkeypatch.setattr(scraping.time, "sleep", lambda _s: None)
    return fetched


def test_parse_int():
    assert parse_int("1,808") == 1808
    assert parse_int(" 5+ ") == 5


def test_scrape_dependents_paginates(fake_web):
    base = "https://github.com/o/r/network/dependents"
    fake_web.pages[base] = PAGE_1
    fake_web.pages[f"{base}?page=2"] = PAGE_2

    records = list(scrape_dependents(_response(SINGLE_PACKAGE_MENU, base), LOGGER))

    assert records == [
        {"name_with_owner": "a/one", "stars": 1808, "forks": 5},
        {"name_with_owner": "b/two", "stars": 12, "forks": 3},
        {"name_with_owner": "c/three", "stars": 7, "forks": 0},
    ]
    assert fake_web == [base, f"{base}?page=2"]


def test_scrape_dependents_follows_package_links(fake_web):
    menu = """
    <html><body>
      <a class="select-menu-item" href="o/r/network/dependents?package_id=1">P1</a>
      <a class="select-menu-item" href="o/r/network/dependents?package_id=2">P2</a>
    </body></html>
    """
    one = "https://github.com/o/r/network/dependents?package_id=1"
    two = "https://github.com/o/r/network/dependents?package_id=2"
    fake_web.pages[one] = f"<html>{_repo_row('a/one', '1', '2')}</html>"
    fake_web.pages[two] = f"<html>{_repo_row('b/two', '3', '4')}</html>"

    records = list(scrape_dependents(_response(menu), LOGGER))

    assert [r["name_with_owner"] for r in records] == ["a/one", "b/two"]
    assert fake_web == [one, two]


def test_scrape_dependents_mismatched_counts_raise(fake_web):
    url = "https://github.com/o/r/network/dependents"
    fake_web.pages[url] = (
        '<html><a data-hovercard-type="repository" href="/a/one">a/one</a></html>'
    )

    with pytest.raises(IndexError, match="Could not find star and fork info"):
        list(scrape_dependents(_response(SINGLE_PACKAGE_MENU, url), LOGGER))


METRICS_HTML = """
<html><body>
  <span id="issues-repo-tab-count" title="1,234">1.2k</span>
  <span id="pull-requests-repo-tab-count" title="56">56</span>
</body></html>
"""


def test_scrape_metrics():
    [metrics] = scrape_metrics(_response(METRICS_HTML), LOGGER)

    assert metrics["open_issues"] == 1234
    assert metrics["open_prs"] == 56
    assert metrics["dependents"] == 0
    assert metrics["contributors"] == 0


def test_scrape_metrics_unparseable_counter_raises():
    html = '<span id="issues-repo-tab-count">1</span>'
    with pytest.raises(IndexError, match="Could not find issues or prs info"):
        scrape_metrics(_response(html), LOGGER)


def test_parse_counter():
    from bs4 import BeautifulSoup

    tag = BeautifulSoup('<span title="5+">x</span>', "html.parser").span
    assert parse_counter(tag) == 5
    assert parse_counter(None) == 0
