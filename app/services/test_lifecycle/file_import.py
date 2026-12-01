"""Shared import of a feature file: parsing, Git source reading and filling a draft revision.

Used by "Importa da Git" (into an existing draft) and by the creation of a feature from a file
(uploaded or on Git). Nothing here commits or records history: callers own the transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_lifecycle import (
    TlFeature,
    TlFeatureRevision,
    TlScenario,
    TlScenarioAlias,
    TlScenarioContent,
    TlScope,
)
from app.services.test_lifecycle.category_tags import known_tags
from app.services.test_lifecycle.feature_parser import (
    ParsedFeature,
    normalize_text,
    parse_feature_file,
)
from app.services.test_lifecycle.git_import_file import (
    ImportFileNotFound,
    ImportParseError,
    resolve_blob,
)
from app.services.test_lifecycle.migration import (
    _POLARITY,
    _feature_tags,
    _scenarios_from_file,
    is_identity_tag,
    is_keepable,
    test_type_of,
)
from app.services.test_lifecycle.tags import TEST_TYPES


@dataclass
class ParsedImport:
    text: str
    parsed: ParsedFeature
    feature_tags: list[str]
    ignored_tags: list[str]
    test_type: str | None
    header_code: str | None
    allowed: set[str]


async def parse_import_text(db: AsyncSession, text: str) -> ParsedImport:
    """Parses a feature file; raises `ImportParseError` on errors or when it has no scenarios.

    Reads the tag catalog and then rolls back, so callers can go to the network next.
    """
    # feature-level tags are pushed onto the scenarios only when they are catalog, status or flaky
    allowed = await known_tags(db)
    await db.rollback()
    text = normalize_text(text)
    parsed = parse_feature_file(text, allowed_extra=())
    if parsed.errors:
        raise ImportParseError(parsed.errors)
    if not parsed.scenarios:
        raise ImportParseError(["Il file non contiene scenari"])
    feature_tags = _feature_tags(text)
    scenario_names = [t.lstrip("@") for sc in parsed.scenarios for t in sc.all_tags]
    feature_names = [t.lstrip("@") for t in feature_tags]
    # Reported, not imported: feature-level tags outside the catalog, and scenario tags that
    # could never be saved again (format). Test types and identities are not "ignored".
    ignored = sorted(
        {
            n
            for n in scenario_names + feature_names
            if not is_identity_tag(n)
            and n.lower() not in _POLARITY
            and n not in TEST_TYPES
            and (
                (n in scenario_names and not is_keepable(n))
                or (n in feature_names and n not in scenario_names and n not in allowed)
            )
        }
    )
    return ParsedImport(
        text=text,
        parsed=parsed,
        feature_tags=feature_tags,
        ignored_tags=ignored,
        test_type=test_type_of(feature_tags),
        header_code=parsed.code,
        allowed=set(allowed),
    )


async def read_git_source(client: Any, url: str) -> tuple[str, str, Any]:
    """`(branch, path, file)` of a GitHub blob link.

    Raises `ImportUrlInvalid` or `ImportFileNotFound`.
    """
    branch, path = await resolve_blob(client, url)
    file = await client.get_file(path, branch)
    if file is None:
        raise ImportFileNotFound(path)
    return branch, path, file


async def fill_revision(
    db: AsyncSession,
    feature: TlFeature,
    rev: TlFeatureRevision,
    scope: TlScope,
    data: ParsedImport,
) -> tuple[int, int]:
    """Replaces the draft's scenarios with the file's: `(replaced, imported)` scenario counts.

    New hub identities are numbered after the highest one in use; the file's old identity tags
    become aliases. No commit, no history event.
    """
    replaced = (
        await db.execute(
            select(func.count())
            .select_from(TlScenarioContent)
            .where(TlScenarioContent.revision_id == rev.id)
        )
    ).scalar_one()
    await db.execute(delete(TlScenarioContent).where(TlScenarioContent.revision_id == rev.id))
    # identities used only by this draft go away (those of the published revision stay)
    await db.execute(
        delete(TlScenario).where(
            TlScenario.feature_id == feature.id,
            ~exists().where(TlScenarioContent.scenario_id == TlScenario.id),
        )
    )
    used = (
        await db.execute(
            select(func.max(TlScenario.number)).where(TlScenario.feature_id == feature.id)
        )
    ).scalar_one()
    start = (used or 0) + 1
    specs = _scenarios_from_file(
        data.parsed,
        data.feature_tags,
        data.allowed,
        scope.code,
        feature.number,
        start=start,
        keep_all=True,
    )
    if data.test_type is not None:
        feature.test_type = data.test_type
    aliases = set((await db.execute(select(TlScenarioAlias.alias))).scalars())
    for position, spec in enumerate(specs, start=1):
        scenario = TlScenario(feature_id=feature.id, number=spec["number"], tag=spec["tag"])
        db.add(scenario)
        await db.flush()
        db.add(
            TlScenarioContent(
                revision_id=rev.id,
                scenario_id=scenario.id,
                position=position,
                title=spec["title"][:500],
                kind=spec["kind"],
                polarity=spec["polarity"],
                extra_tags=spec["extra_tags"],
                steps=spec["steps"],
                examples=spec["examples"],
                detail_link=spec["detail_link"],
            )
        )
        old = spec["old"]
        if old and old not in aliases and old != spec["tag"].lstrip("@"):
            db.add(TlScenarioAlias(scenario_id=scenario.id, alias=old))
            aliases.add(old)
    feature.next_scenario_number = start + len(specs)
    rev.description = data.parsed.description
    rev.background_steps = data.parsed.background_steps
    rev.lock_version += 1
    return int(replaced), len(specs)
