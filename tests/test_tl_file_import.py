# ruff: noqa: S101, F811
"""Create from file, Task 1: shared parsing of an imported feature file."""

from __future__ import annotations

import pytest

from app.services.test_lifecycle import file_import
from app.services.test_lifecycle.git_import_file import ImportParseError
from tests._db import TestSession
from tests.test_tl_import_git import FILE

API_FILE = FILE.replace(
    "@fdr3_011_Recupero_FdR_Pubblicati_Organizzazione\n",
    "@fdr3_011_Recupero_FdR_Pubblicati_Organizzazione @api\n",
)

NO_SCENARIOS = """#language: it
Funzionalità: Vuota
  Solo descrizione.
"""


async def test_parse_import_text_reports_title_scenarios_and_test_type():
    async with TestSession() as s:
        data = await file_import.parse_import_text(s, API_FILE)
    assert data.parsed.title == "Recupero FdR pubblicati per organizzazione"
    assert len(data.parsed.scenarios) == 2
    assert data.test_type == "api"
    assert data.header_code is None


async def test_parse_import_text_reads_the_hub_header():
    async with TestSession() as s:
        data = await file_import.parse_import_text(s, "# qa-hub: FdR3_007\n" + FILE)
    assert data.header_code == "FdR3_007"


async def test_parse_import_text_rejects_a_file_without_scenarios():
    async with TestSession() as s:
        with pytest.raises(ImportParseError) as exc:
            await file_import.parse_import_text(s, NO_SCENARIOS)
    assert "Il file non contiene scenari" in exc.value.reasons
