# ruff: noqa: S101
"""Parsing of the BRD and SRS requirement tables from the Confluence storage format."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.test_lifecycle.requirement_parser import (
    RequirementParseError,
    parse_requirements_page,
)

FIXTURES = Path(__file__).parent / "fixtures" / "requirements"


def _page(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_brd_page_yields_all_requirements_in_order():
    result = parse_requirements_page(_page("brd_pfm1.xhtml"), "brd")
    assert [r.doc_ref for r in result.requirements] == [f"PFM-1_BRD_{n:02d}" for n in range(1, 15)]
    assert result.warnings == []


def test_brd_fields_and_stray_whitespace():
    result = parse_requirements_page(_page("brd_pfm1.xhtml"), "brd")
    by_ref = {r.doc_ref: r for r in result.requirements}
    third = by_ref["PFM-1_BRD_03"]  # the id carries a leading space and a nbsp in the page
    assert third.title.startswith("Avvio di un pagamento tramite POS fisico")
    assert third.importance == "must"
    assert "- importo;" in third.description
    assert "- NAV" in third.description
    assert third.req_type is None
    # bold in the title cell is dropped, the title stays on one line
    assert by_ref["PFM-1_BRD_01"].title.startswith("Irreversibilità, Gestione Asincrona")
    assert "\n" not in by_ref["PFM-1_BRD_01"].title
    # paragraphs of the description are kept apart
    assert "\n" in by_ref["PFM-1_BRD_01"].description


def test_brd_notes_keep_the_cross_references():
    result = parse_requirements_page(_page("brd_pfm1.xhtml"), "brd")
    fourteen = next(r for r in result.requirements if r.doc_ref == "PFM-1_BRD_14")
    assert "PFM-1_BRD_06" in fourteen.notes
    assert "PFM-1_BRD_07" in fourteen.notes


def test_empty_srs_template_has_no_requirements_and_a_warning():
    result = parse_requirements_page(_page("srs_template.xhtml"), "srs")
    assert result.requirements == []
    assert len(result.warnings) == 1


def test_srs_table_columns():
    result = parse_requirements_page(_page("srs_filled.xhtml"), "srs")
    by_ref = {r.doc_ref: r for r in result.requirements}
    first = by_ref["PFM-1_SRS_01"]
    assert first.req_type == "F"
    assert first.importance == "must"
    assert first.jira_issue == "PQ-10"
    assert len(first.title) <= 80
    assert first.description.startswith("Il layer POS espone una API idempotente")
    assert "PFM-1_BRD_03" in first.notes
    assert by_ref["PFM-1_SRS_02"].req_type == "NF"
    assert by_ref["PFM-1_SRS_02"].importance == "should"
    assert "REQ-17" in by_ref  # a non standard id is kept as written


def test_unknown_importance_is_a_warning_and_none():
    result = parse_requirements_page(_page("srs_filled.xhtml"), "srs")
    odd = next(r for r in result.requirements if r.doc_ref == "PFM-1_SRS_03")
    assert odd.importance is None
    assert any("PFM-1_SRS_03" in w for w in result.warnings)


def test_page_without_a_requirements_table_fails():
    with pytest.raises(RequirementParseError):
        parse_requirements_page("<h1>Nothing</h1><p>No table here</p>", "brd")


def test_a_brd_page_is_not_an_srs_page():
    with pytest.raises(RequirementParseError):
        parse_requirements_page(_page("brd_pfm1.xhtml"), "srs")


def test_an_srs_page_is_not_a_brd_page():
    with pytest.raises(RequirementParseError):
        parse_requirements_page(_page("srs_filled.xhtml"), "brd")


def _brd_with_importance(cell_html: str) -> str:
    return (
        "<table><tbody><tr><th></th><th>Business Requirement</th><th>Description</th>"
        "<th>Importance</th></tr>"
        f"<tr><td><h5>PFM-1_BRD_01</h5></td><td>Titolo</td><td>Testo</td><td>{cell_html}</td></tr>"
        "</tbody></table>"
    )


_STATUS_MACRO = (
    '<ac:structured-macro ac:name="status" ac:schema-version="1" ac:macro-id="m1">'
    '<ac:parameter ac:name="title">MUST have</ac:parameter>'
    '<ac:parameter ac:name="colour">Red</ac:parameter></ac:structured-macro>'
)
_STATUS_ADF = (
    '<ac:adf-extension><ac:adf-node type="status">'
    '<ac:adf-attribute key="text">MUST have</ac:adf-attribute>'
    '<ac:adf-attribute key="color">red</ac:adf-attribute>'
    '<ac:adf-attribute key="localId">0c1d2e3f-aaaa-bbbb-cccc-1234567890ab</ac:adf-attribute>'
    '<ac:adf-attribute key="style">bold</ac:adf-attribute></ac:adf-node>'
    '<ac:adf-fallback><span class="status-macro aui-lozenge">MUST have</span></ac:adf-fallback>'
    "</ac:adf-extension>"
)
_STATUS_SPAN = '<span data-type="status" data-color="red" data-status-style="bold">MUST have</span>'


@pytest.mark.parametrize(
    "cell",
    [
        pytest.param(f"<p>{_STATUS_MACRO}</p>", id="status-macro"),
        pytest.param(f"<p>{_STATUS_ADF}</p>", id="adf-status"),
        pytest.param(f"<p>{_STATUS_SPAN}</p>", id="status-span"),
        pytest.param("<p>MUST have</p>", id="plain-text"),
    ],
)
def test_importance_is_read_from_a_status_lozenge_in_every_storage_form(cell):
    result = parse_requirements_page(_brd_with_importance(cell), "brd")
    assert result.requirements[0].importance == "must"
    assert result.warnings == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("MUST HAVE", "must"),
        ("MUST-HAVE", "must"),
        ("must_have", "must"),
        ("Must Have", "must"),
        ("MUST", "must"),
        ("Should have", "should"),
        ("SHOULD-HAVE", "should"),
        ("Could have", "could"),
        ("COULD", "could"),
        ("Won't have", "wont"),
        ("WON’T HAVE", "wont"),
        ("WONT-HAVE", "wont"),
        ("Will not have", "wont"),
    ],
)
def test_importance_accepts_spaces_hyphens_underscores_and_any_case(text, expected):
    result = parse_requirements_page(_brd_with_importance(f"<p>{text}</p>"), "brd")
    assert result.requirements[0].importance == expected


def test_a_missing_importance_is_reported_not_silently_defaulted():
    result = parse_requirements_page(_brd_with_importance("<p></p>"), "brd")
    assert result.requirements[0].importance is None
    assert any("PFM-1_BRD_01" in w and "importanza" in w.lower() for w in result.warnings)
