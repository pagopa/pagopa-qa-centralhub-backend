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
