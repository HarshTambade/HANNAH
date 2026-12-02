"""What an HTML body shows, what it hides, and where its links go. Nothing is rendered, run or loaded."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin

MAX_LINKS = 500
MAX_DEPTH = 500
_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"})
_BREAKS = frozenset({"p", "div", "br", "tr", "li", "td", "th", "h1", "h2", "h3", "h4", "table", "section", "article", "blockquote"})
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?:\.0*)?(?:px|pt|em|%)?\s*(?:;|$|!)|opacity\s*:\s*0(?:\.0*)?\s*(?:;|$|!)|max-height\s*:\s*0(?:px)?\s*(?:;|$|!)|mso-hide\s*:\s*all")
_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"'\u00a0]{3,2000}|\bwww\.[^\s<>\"'\u00a0]{3,2000}", re.IGNORECASE)


@dataclass(frozen=True)
class Link:
    url: str
    text: str
    origin: str  # "anchor", "form", "frame", "refresh" or "text"


@dataclass
class Document:
    text: str = ""
    hidden_text: str = ""
    links: list[Link] = field(default_factory=list)
    has_script: bool = False
    has_password_field: bool = False
    has_form: bool = False
    remote_images: int = 0
    incomplete: bool = False


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.document = Document()
        self._shown: list[str] = []
        self._hidden: list[str] = []
        # (tag, hidden, silent): silent text belongs to no reader (script, style).
        self._stack: list[tuple[str, bool, bool]] = []
        self._anchor: tuple[str, list[str]] | None = None
        self._base = ""

    def _link(self, url: str | None, text: str, origin: str) -> None:
        if not url or not url.strip():
            return
        if len(self.document.links) >= MAX_LINKS:
            self.document.incomplete = True
            return
        # Browsers drop these inside an address.
        cleaned = re.sub(r"[\t\r\n]", "", url.strip())[:4000]
        try:
            full = urljoin(self._base, cleaned) if self._base else cleaned
        except ValueError:
            full = cleaned
        self.document.links.append(Link(full, " ".join(text.split())[:300], origin))

    def _close_anchor(self) -> None:
        if self._anchor is not None:
            self._link(self._anchor[0], "".join(self._anchor[1]), "anchor")
            self._anchor = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in reversed(attrs)}
        if tag in _BREAKS:
            self._put("\n")
        if tag == "base" and not self._base:
            self._base = values.get("href", "")[:4000]
        elif tag in {"a", "area"}:
            self._close_anchor()
            if tag == "area":
                self._link(values.get("href"), values.get("alt", ""), "anchor")
            elif "href" in values or "xlink:href" in values:
                self._anchor = (values.get("href") or values.get("xlink:href", ""), [])
        elif tag == "form":
            self.document.has_form = True
            self._link(values.get("action"), "", "form")
        elif tag in {"button", "input"}:
            self._link(values.get("formaction"), "", "form")
            if values.get("type", "").strip().lower() == "password":
                self.document.has_password_field = True
        elif tag in {"iframe", "frame", "object", "embed"}:
            self._link(values.get("src") or values.get("data"), "", "frame")
        elif tag == "meta" and values.get("http-equiv", "").strip().lower() == "refresh":
            match = re.search(r"url\s*=\s*['\"]?([^'\">]+)", values.get("content", ""), re.IGNORECASE)
            self._link(match.group(1) if match else None, "", "refresh")
        elif tag == "img":
            if self._anchor is not None:
                self._anchor[1].append(values.get("alt", ""))
            if values.get("src", "").strip().lower().startswith(("http:", "https:", "//")):
                self.document.remote_images += 1
        if tag == "script":
            self.document.has_script = True
        if any(name.startswith("on") and len(name) > 4 for name in values):
            self.document.has_script = True
        if tag not in _VOID:
            parent = self._stack[-1] if self._stack else ("", False, False)
            hidden = parent[1] or "hidden" in values or bool(_HIDDEN_STYLE.search(values.get("style", "").lower()[:2000]))
            if len(self._stack) >= MAX_DEPTH:
                self.document.incomplete = True
            else:
                self._stack.append((tag, hidden, parent[2] or tag in {"script", "style", "head", "title", "template", "noscript"}))

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._close_anchor()
        if tag in _BREAKS:
            self._put("\n")
        # MAX_DEPTH bounds this search.
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                del self._stack[index:]
                return

    def _put(self, text: str) -> None:
        hidden, silent = (self._stack[-1][1], self._stack[-1][2]) if self._stack else (False, False)
        if silent:
            return
        (self._hidden if hidden else self._shown).append(text)
        if self._anchor is not None and not hidden:
            self._anchor[1].append(text)

    def handle_data(self, data: str) -> None:
        self._put(data)

    def finish(self) -> Document:
        self._close_anchor()
        self.document.text = _tidy("".join(self._shown))
        self.document.hidden_text = _tidy("".join(self._hidden))
        return self.document


def _tidy(text: str) -> str:
    return re.sub(r"[ \t\u00a0]+", " ", re.sub(r"\s*\n\s*", "\n", text)).strip()


def links_in_text(text: str) -> list[Link]:
    return [Link(match.group().rstrip(".,;:!?)]}>'\""), "", "text") for match in list(_URL_IN_TEXT.finditer(text))[:MAX_LINKS]]


def read(html: str, plain: str) -> Document:
    document = Document()
    if html:
        reader = _Reader()
        try:
            reader.feed(html)
            reader.close()
        except (ValueError, AssertionError, RecursionError):
            reader.document.incomplete = True
        document = reader.finish()
    known = {link.url.rstrip("/") for link in document.links}
    document.links += [link for link in links_in_text(f"{plain}\n{document.text}") if link.url.rstrip("/") not in known][:MAX_LINKS]
    document.text = document.text if len(document.text) >= len(plain) / 2 else f"{document.text}\n{plain}".strip()
    return document
