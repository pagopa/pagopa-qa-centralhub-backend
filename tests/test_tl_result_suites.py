# ruff: noqa: S101
"""Which suite a scope's results come from: registry match first, then the folder convention."""

from __future__ import annotations

from app.services.test_lifecycle.result_suites import suite_of

REGISTRY = {
    "fdr3": "src/integration/fdr3",
    "checkout": "src/e2e/checkout",
    "checkout-cart": "src/e2e/checkout/cart",
}


def test_the_registry_suite_holding_the_root_folder_wins() -> None:
    assert suite_of("src/integration/fdr3/features", REGISTRY) == "fdr3"
    assert suite_of("/src/integration/fdr3/", REGISTRY) == "fdr3"
    # the deepest behave_path holding the folder
    assert suite_of("src/e2e/checkout/cart/features", REGISTRY) == "checkout-cart"
    assert suite_of("src/e2e/checkout/features", REGISTRY) == "checkout"


def test_without_a_registry_match_the_folder_convention_names_the_suite() -> None:
    assert suite_of("src/integration/wisp/features/nodoInviaRPT", REGISTRY) == "wisp"
    assert suite_of("src/integration/wisp/features", None) == "wisp"
    # a prefix of a suite folder is not that suite
    assert suite_of("src/integration/fdr", REGISTRY) == "fdr"


def test_no_folder_or_an_unconventional_one_has_no_suite() -> None:
    assert suite_of(None, REGISTRY) is None
    assert suite_of("  ", REGISTRY) is None
    assert suite_of("features/ambito", REGISTRY) is None
    assert suite_of("src/integration", REGISTRY) is None
