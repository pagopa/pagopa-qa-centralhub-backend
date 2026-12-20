"""Which test suite each scope's results come from.

Test results carry the suite id of the NRT registry (`test_suites.test_object`, e.g. `fdr3`),
while a scope has a root folder on the repository (e.g. `src/integration/fdr3/features`). The
suite of a scope is the registry suite whose `behave_path` holds its root folder; without a
match (or when the registry cannot be read) it is the `<suite>` of `src/<type>/<suite>/...`, the
repository convention the suite ids follow. A scope without a root folder has no suite.

The results of a traceability object come from the suites of its linked scopes.
"""

from __future__ import annotations

from collections.abc import Iterable

_CONVENTION_DEPTH = 3  # src/<type>/<suite>


def _norm(path: str | None) -> str:
    return (path or "").strip().strip("/")


def suite_of(folder: str | None, paths: dict[str, str] | None) -> str | None:
    """Suite id of a scope root folder; `paths` maps registry suite ids to their behave_path."""
    root = _norm(folder)
    if not root:
        return None
    matches = [
        (len(path), suite)
        for suite, raw in (paths or {}).items()
        if (path := _norm(raw)) and (root == path or root.startswith(path + "/"))
    ]
    if matches:
        return max(matches)[1]
    parts = root.split("/")
    if len(parts) >= _CONVENTION_DEPTH and parts[0] == "src":
        return parts[2]
    return None


async def registry_paths() -> dict[str, str] | None:
    """The registry's suite paths (None when it cannot be read; the convention applies)."""
    # imported here: the quality gate service pulls in the GitHub client and settings
    from app.services import quality_gate

    return await quality_gate.get_nrt_suite_paths()


async def suites_of(folders: Iterable[str | None]) -> list[str | None]:
    """Suite of each folder, in order."""
    folders = list(folders)
    paths = await registry_paths() if any(_norm(f) for f in folders) else None
    return [suite_of(f, paths) for f in folders]
