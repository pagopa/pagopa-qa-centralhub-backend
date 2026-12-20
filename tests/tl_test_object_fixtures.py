# ruff: noqa: S101
"""Shared fixtures: a scope linked to a fresh test object with an initiative prefix.

Import the fixtures into a test module next to `scope` and `_use_test_db`
(`from tests.test_tl_features import ...`), they use those and the `client` fixture.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete

from app.models.test_lifecycle import TlTestObject
from app.models.test_metrics import TestSuite
from tests._db import TestSession

BASE = "/api/v1/test-lifecycle"


async def link_test_object(client, scope: dict, name: str | None = None) -> dict:
    """Creates a test suite named `name` (making it a candidate) and links the scope to it; the
    scope's root folder follows the repository convention, so the results of `name` count."""
    name = name or f"TO{uuid.uuid4().hex[:8]}"
    async with TestSession() as s:
        s.add(TestSuite(test_object=name, test_type="integration", test_object_version="1.0"))
        await s.commit()
    resp = await client.patch(
        f"{BASE}/scopes/{scope['id']}",
        json={"test_object": name, "repo_folder": f"src/integration/{name}/features"},
    )
    assert resp.status_code == 200, resp.text
    return {"id": resp.json()["test_object_id"], "name": name}


async def drop_test_object(test_object: dict) -> None:
    async with TestSession() as s:
        await s.execute(delete(TlTestObject).where(TlTestObject.name == test_object["name"]))
        await s.execute(delete(TestSuite).where(TestSuite.test_object == test_object["name"]))
        await s.commit()


@pytest.fixture
async def initiative(client, scope):
    """A scope linked to a test object; `prefix` is an initiative id usable in requirement codes."""
    test_object = await link_test_object(client, scope)
    prefix = "Q" + uuid.uuid4().hex[:6].upper() + "-1"
    yield {"scope": scope, "test_object": test_object, "prefix": prefix}
    await drop_test_object(test_object)
