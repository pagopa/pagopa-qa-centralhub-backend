# ruff: noqa: S101
"""The scope root a migration proposes when a suite keeps its feature files in subfolders."""

from app.services.test_lifecycle.migration import scope_root


def test_first_file_sets_the_root():
    assert scope_root(None, "src/integration/wisp/features/nodoInviaCarrelloRPT") == (
        "src/integration/wisp/features/nodoInviaCarrelloRPT"
    )


def test_a_sibling_subfolder_widens_the_root_to_the_common_parent():
    root = scope_root(
        "src/integration/wisp/features/nodoInviaCarrelloRPT",
        "src/integration/wisp/features/nodoInviaRPT",
    )
    assert root == "src/integration/wisp/features"
    assert scope_root(root, "src/integration/wisp/features/nodoInviaRPT/deep") == root


def test_another_suite_never_widens_the_root_above_the_suite():
    assert scope_root("src/integration/wisp/features", "src/integration/gec/feature") == (
        "src/integration/wisp/features"
    )
    assert scope_root("src/integration/wisp", "src/e2e/wisp") == "src/integration/wisp"
