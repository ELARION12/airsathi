"""Static checks on the UI: accessibility structure and DOM-injection safety."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
SCRIPTS = {path.name: path.read_text(encoding="utf-8") for path in (STATIC / "js").glob("*.js")}


class Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str]]] = []
        self.label_for: set[str] = set()
        self.headings: list[int] = []
        self.inline_script = False
        self._in_script = False
        self._title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        self.tags.append((tag, values))
        if tag == "label" and "for" in values:
            self.label_for.add(values["for"])
        if re.fullmatch(r"h[1-6]", tag):
            self.headings.append(int(tag[1]))
        self._in_script = tag == "script"
        self._in_title = tag == "title"

    def handle_endtag(self, tag: str) -> None:
        self._in_script = self._in_script and tag != "script"
        self._in_title = self._in_title and tag != "title"

    def handle_data(self, data: str) -> None:
        if self._in_script and data.strip():
            self.inline_script = True
        if self._in_title:
            self._title += data

    @property
    def title(self) -> str:
        return self._title.strip()

    def find(self, tag: str) -> list[dict[str, str]]:
        return [attrs for name, attrs in self.tags if name == tag]


@pytest.fixture(scope="module")
def page() -> Page:
    parser = Page()
    parser.feed(HTML)
    return parser


def test_document_basics(page: Page) -> None:
    assert page.find("html")[0]["lang"] == "en"
    assert page.title
    assert any(m.get("name") == "viewport" for m in page.find("meta"))
    assert len(page.find("main")) == 1 and page.find("main")[0]["id"] == "main"


def test_skip_link_is_first_focusable(page: Page) -> None:
    first_link = page.find("a")[0]
    assert first_link["href"] == "#main"


def test_heading_outline(page: Page) -> None:
    assert page.headings.count(1) == 1
    assert page.headings[0] == 1
    for previous, current in zip(page.headings, page.headings[1:], strict=False):
        assert current <= previous + 1, "headings must not skip levels"


def test_every_form_control_has_a_label(page: Page) -> None:
    for tag in ("input", "select", "textarea"):
        for attrs in page.find(tag):
            if attrs.get("type") in {"hidden", "submit", "button"}:
                continue
            labelled = (
                attrs.get("id") in page.label_for
                or "aria-label" in attrs
                or "aria-labelledby" in attrs
            )
            assert labelled, f"unlabelled <{tag}> {attrs}"


def test_buttons_declare_type_and_images_have_alt(page: Page) -> None:
    assert all(attrs.get("type") in {"button", "submit"} for attrs in page.find("button"))
    assert all("alt" in attrs for attrs in page.find("img"))


def test_dynamic_regions_are_announced(page: Page) -> None:
    live = [
        attrs
        for _, attrs in page.tags
        if attrs.get("aria-live") or attrs.get("role") in {"status", "log", "alert"}
    ]
    assert len(live) >= 4
    assert any(
        attrs.get("id") == "chat-log" and attrs.get("role") == "log" for _, attrs in page.tags
    )


def test_data_tables_have_captions() -> None:
    assert HTML.count("<table") == HTML.count("<caption")


def test_csp_compatible_markup(page: Page) -> None:
    assert not page.inline_script
    assert all(attrs.get("src") for attrs in page.find("script"))
    assert not page.find("style")
    for _, attrs in page.tags:
        assert "style" not in attrs, "inline styles are blocked by the CSP"
        assert not any(name.startswith("on") for name in attrs), "inline handlers are blocked"


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_scripts_never_inject_html(name: str) -> None:
    code = "\n".join(
        line for line in SCRIPTS[name].splitlines() if not line.lstrip().startswith("//")
    )
    for sink in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ):
        assert sink not in code, f"{name} uses {sink}"


def test_reduced_motion_and_focus_styles() -> None:
    css = (STATIC / "css" / "styles.css").read_text(encoding="utf-8")
    assert "prefers-reduced-motion" in css
    assert ":focus-visible" in css
    assert "prefers-color-scheme: dark" in css
