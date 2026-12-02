"""Reads the requirements table of a BRD or SRS page (Confluence storage format).

Pure function. The table is located by its header cells, not by position; cell text is
normalised (stray spaces, bold, links, nested paragraphs). Anything it cannot interpret becomes a
warning, a page without a requirements table is an error.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from app.services.test_lifecycle.confluence_page import _Node, _rows, _TreeBuilder

_JIRA_KEY = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")
_BLOCK_TAGS = {
    "p",
    "li",
    "br",
    "div",
    "tr",
    "ul",
    "ol",
    "table",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
}
_IMPORTANCE = {
    "must": "must",
    "should": "should",
    "could": "could",
    "wont": "wont",
    "willnot": "wont",
}
_PLACEHOLDER_PREFIX = "inserire"
_TITLE_MAX = 80


class RequirementParseError(Exception):
    """The page has no requirements table of the expected kind."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class ParsedRequirement:
    doc_ref: str
    title: str
    description: str
    importance: str | None
    req_type: str | None
    jira_issue: str | None
    notes: str


@dataclass
class ParseResult:
    kind: str
    requirements: list[ParsedRequirement] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _plain(node: _Node) -> str:
    return "".join(c if isinstance(c, str) else _plain(c) for c in node.children).strip()


def _status_text(node: _Node) -> str | None:
    """Text of a status lozenge, in the three ways Confluence stores it, else None."""
    if node.tag == "ac:structured-macro" and node.attrs.get("ac:name") == "status":
        for child in node.children:
            if isinstance(child, _Node) and child.attrs.get("ac:name") == "title":
                return _plain(child)
        return ""
    if node.tag == "ac:adf-node" and node.attrs.get("type") == "status":
        for child in node.children:
            if isinstance(child, _Node) and child.attrs.get("key") == "text":
                return _plain(child)
        return ""
    return None


def _collect(node: _Node, out: list[str]) -> None:
    status = _status_text(node)
    if status is not None:
        out.append(status)
        return
    if node.tag == "ac:adf-extension":
        # the new editor wraps its nodes: a status carries its own text; for anything else only the
        # fallback holds readable text (the node's attributes are metadata, not content)
        inner = next((n for n in node.find_all("ac:adf-node") if _status_text(n) is not None), None)
        if inner is not None:
            out.append(_status_text(inner) or "")
            return
        for child in node.children:
            if isinstance(child, _Node) and child.tag == "ac:adf-fallback":
                for grand in child.children:
                    out.append(grand) if isinstance(grand, str) else _collect(grand, out)
        return
    block = node.tag in _BLOCK_TAGS
    if block:
        out.append("\n")
    if node.tag == "li":
        out.append("- ")
    for child in node.children:
        if isinstance(child, str):
            out.append(child)
        elif child.tag not in ("ac:parameter", "ac:adf-attribute"):
            _collect(child, out)
    if block:
        out.append("\n")


def _rich(cell: _Node | None) -> str:
    """Cell text with paragraph and list-item breaks kept, whitespace normalised."""
    if cell is None:
        return ""
    parts: list[str] = []
    _collect(cell, parts)
    lines = (" ".join(line.replace("\xa0", " ").split()) for line in "".join(parts).split("\n"))
    return "\n".join(line for line in lines if line and line != "-")


def _line(cell: _Node | None) -> str:
    return " ".join(_rich(cell).split())


def _label(cell: _Node) -> str:
    return " ".join(_line(cell).lower().split())


def _importance(raw: str) -> str | None:
    key = re.sub(r"[^a-z]", "", raw.casefold()).removesuffix("have")
    return _IMPORTANCE.get(key)


def _req_type(raw: str) -> str | None:
    key = raw.casefold().strip()
    if not key:
        return None
    if key.startswith("non") or key == "nf":
        return "NF"
    if key == "f" or key.startswith("funzional"):
        return "F"
    return None


def _columns(header: list[_Node], kind: str) -> dict[str, int] | None:
    labels = [_label(c) for c in header]

    def find(pred) -> int | None:
        return next((i for i, label in enumerate(labels) if pred(label)), None)

    importance = find(lambda s: s.startswith("importance"))
    if importance is None:
        return None
    notes = find(lambda s: s.startswith("notes"))
    if kind == "brd":
        title = find(lambda s: "business requirement" in s)
        if title is None:
            return None
        cols = {"title": title, "description": find(lambda s: s == "description")}
    else:
        text = find(lambda s: s == "requirement")
        if text is None:
            return None
        cols = {"text": text, "type": find(lambda s: s.startswith("type"))}
        cols["jira"] = find(lambda s: s.startswith("jira"))
    cols["importance"] = importance
    cols["notes"] = notes
    return {k: v for k, v in cols.items() if v is not None}


def _cell(cells: list[_Node], cols: dict[str, int], name: str) -> _Node | None:
    index = cols.get(name)
    return cells[index] if index is not None and index < len(cells) else None


def parse_requirements_page(storage: str, kind: Literal["brd", "srs"]) -> ParseResult:
    builder = _TreeBuilder()
    builder.feed(storage)
    builder.close()
    for table in builder.root.find_all("table"):
        rows = _rows(table)
        header_index = next((i for i, r in enumerate(rows) if r), None)
        if header_index is None:
            continue
        cols = _columns(rows[header_index], kind)
        if cols is None:
            continue
        return _parse_rows(rows[header_index + 1 :], cols, kind)
    label = "Business Requirements" if kind == "brd" else "Requirements"
    raise RequirementParseError(f"Nessuna tabella «{label}» trovata nella pagina")


def _parse_rows(rows: list[list[_Node]], cols: dict[str, int], kind: str) -> ParseResult:
    result = ParseResult(kind=kind)
    seen: set[str] = set()
    for cells in rows:
        if not cells:
            continue
        ref = _line(cells[0])
        if not ref or (kind == "srs" and ref.casefold().startswith(_PLACEHOLDER_PREFIX)):
            continue
        if ref.casefold() in seen:
            result.warnings.append(f"{ref}: identificativo duplicato nel documento, ignorato")
            continue
        seen.add(ref.casefold())
        raw_importance = _line(_cell(cells, cols, "importance"))
        importance = _importance(raw_importance)
        if not raw_importance:
            result.warnings.append(f"{ref}: importanza mancante")
        elif importance is None:
            result.warnings.append(f"{ref}: importanza non riconosciuta «{raw_importance}»")
        notes = _rich(_cell(cells, cols, "notes"))
        if kind == "brd":
            title = _line(_cell(cells, cols, "title"))
            description = _rich(_cell(cells, cols, "description"))
            req_type = None
            jira = None
        else:
            description = _rich(_cell(cells, cols, "text"))
            title = _line(_cell(cells, cols, "text"))[:_TITLE_MAX].rstrip()
            raw_type = _line(_cell(cells, cols, "type"))
            req_type = _req_type(raw_type)
            if raw_type and req_type is None:
                result.warnings.append(f"{ref}: tipo non riconosciuto «{raw_type}»")
            found = _JIRA_KEY.search(_line(_cell(cells, cols, "jira")))
            jira = found.group(1) if found else None
        result.requirements.append(
            ParsedRequirement(
                doc_ref=ref,
                title=title or ref,
                description=description,
                importance=importance,
                req_type=req_type,
                jira_issue=jira,
                notes=notes,
            )
        )
    if not result.requirements:
        result.warnings.append("Nessun requisito trovato nella tabella")
    return result
