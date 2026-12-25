"""Real API contracts through an in-memory MCP client; only disposable fixture credentials."""

from __future__ import annotations

import datetime as dt
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from pydantic import SecretStr

from openproject_mcp.client import hal
from openproject_mcp.client.http import OpenProjectClient
from openproject_mcp.config import Settings
from openproject_mcp.server import build_server

pytestmark = pytest.mark.integration


@pytest.fixture
async def live() -> AsyncIterator[tuple[Client[Any], dict[str, Any]]]:
    fixture_path = os.environ.get("OP_MCP_SMOKE_FIXTURE")
    if not fixture_path:
        pytest.fail("Use scripts/live_smoke.py to create a disposable fixture first.")
    fixture = json.loads(Path(fixture_path).read_text())
    for key in ("admin_token", "outsider_token"):
        fixture[key] = SecretStr(fixture[key])
    settings = Settings(_env_file=None, url=fixture["url"], api_key=fixture["admin_token"])
    async with Client(build_server(settings)) as client:
        yield client, fixture


async def call(client: Client[Any], name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = await client.call_tool(name, arguments, raise_on_error=False)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def create(client: Client[Any], fixture: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return await call(
        client,
        "create_work_package",
        {
            "project": fixture["project_id"],
            "type": str(fixture["type_id"]),
            "subject": "Disposable compatibility check",
            "notify": False,
            **extra,
        },
    )


async def test_instance_and_custom_field_roundtrip(
    live: tuple[Client[Any], dict[str, Any]],
) -> None:
    client, fixture = live
    info = await call(client, "get_instance_info", {})
    assert info["core_version"]
    created = await create(client, fixture, custom_fields={fixture["custom_field"]: "created"})
    assert any(
        f["key"] == fixture["custom_field"] and f["value"] == "created"
        for f in created["custom_fields"]
    )
    updated = await call(
        client,
        "update_work_package",
        {
            "id": created["id"],
            "lock_version": created["lock_version"],
            "custom_fields": {"Smoke marker": "updated"},
            "notify": False,
        },
    )
    assert any(f["value"] == "updated" for f in updated["custom_fields"])


async def test_saved_query_has_a_sidebar_view(live: tuple[Client[Any], dict[str, Any]]) -> None:
    client, fixture = live
    saved = await call(
        client,
        "save_query",
        {
            "name": "Disposable sidebar view",
            "project_id": fixture["project_id"],
            "filters": [],
            "public": True,
            "star": True,
        },
    )
    assert saved["notes"] == []
    assert saved["starred"] is True
    assert saved["id"] is not None
    # A runnable, starred query alone doesn't prove it has a sidebar entry.
    settings = Settings(_env_file=None, url=fixture["url"], api_key=fixture["admin_token"])
    async with OpenProjectClient(settings) as api:
        views = hal.collection(await api.get_json("views", params={"pageSize": 100}))
    assert any(
        (query := hal.ref(view, "query")) and query.id == saved["id"] for view in views.elements
    )


async def test_project_attribute_roundtrip(live: tuple[Client[Any], dict[str, Any]]) -> None:
    client, fixture = live
    key = fixture["project_attribute"]
    project = fixture["project_id"]

    def attribute(result: dict[str, Any]) -> dict[str, Any] | None:
        return next((f for f in result["custom_fields"] if f["key"] == key), None)

    by_key = await call(
        client, "update_project", {"id_or_identifier": project, "custom_fields": {key: "by key"}}
    )
    assert attribute(by_key) == {
        "key": key,
        "name": "Smoke attribute",
        "type": "string",
        "value": "by key",
        "value_ids": None,
    }
    await call(
        client,
        "update_project",
        {"id_or_identifier": project, "custom_fields": {"Smoke attribute": "by name"}},
    )
    # A plain read resolves the name from the project's schema link, not from a form.
    read = await call(client, "get_project", {"id_or_identifier": project})
    assert attribute(read) == {
        "key": key,
        "name": "Smoke attribute",
        "type": "string",
        "value": "by name",
        "value_ids": None,
    }
    unknown = await client.call_tool(
        "update_project",
        {"id_or_identifier": project, "custom_fields": {"No such attribute": "x"}},
        raise_on_error=False,
    )
    assert unknown.is_error
    assert f"{key} (Smoke attribute)" in unknown.content[0].text
    cleared = await call(
        client, "update_project", {"id_or_identifier": project, "custom_fields": {key: None}}
    )
    assert attribute(cleared) is None


@pytest.mark.parametrize("cleared", [[], None])
async def test_multi_value_project_attribute_is_set_and_cleared(
    live: tuple[Client[Any], dict[str, Any]], cleared: Any
) -> None:
    client, fixture = live
    key = fixture["project_multi_attribute"]
    project = fixture["project_id"]

    def values(result: dict[str, Any]) -> list[str] | None:
        return next((f["value"] for f in result["custom_fields"] if f["key"] == key), None)

    filled = await call(
        client,
        "update_project",
        {"id_or_identifier": project, "custom_fields": {"Smoke tags": ["Red", "Blue"]}},
    )
    assert sorted(values(filled) or []) == ["Blue", "Red"]
    await call(
        client, "update_project", {"id_or_identifier": project, "custom_fields": {key: cleared}}
    )
    # Read back separately: the clear must have been stored, not just echoed.
    read = await call(client, "get_project", {"id_or_identifier": project})
    assert values(read) is None


async def test_version_assignment_and_clearing(live: tuple[Client[Any], dict[str, Any]]) -> None:
    client, fixture = live
    versions = fixture["version_ids"]
    created = await create(client, fixture, target_versions=versions[:1])
    assert [v["id"] for v in created["target_versions"]] == versions[:1]
    listed = await call(
        client,
        "list_work_packages",
        {
            "project": fixture["project_id"],
            "version_ids": versions[:1],
            "status_scope": "all",
        },
    )
    assert created["id"] in [wp["id"] for wp in listed["items"]]
    if fixture["multiple_versions"]:
        updated = await call(
            client,
            "update_work_package",
            {
                "id": created["id"],
                "target_versions": versions,
                "notify": False,
            },
        )
        assert {v["id"] for v in updated["target_versions"]} == set(versions)
        assert updated["version"] is None
        for version_id in versions:
            listed = await call(
                client,
                "list_work_packages",
                {
                    "project": fixture["project_id"],
                    "version_ids": [version_id],
                    "status_scope": "all",
                },
            )
            assert created["id"] in [wp["id"] for wp in listed["items"]]
    else:
        result = await client.call_tool(
            "update_work_package",
            {
                "id": created["id"],
                "target_versions": versions,
                "notify": False,
            },
            raise_on_error=False,
        )
        assert result.is_error
    cleared = await call(
        client,
        "update_work_package",
        {
            "id": created["id"],
            "target_versions": [],
            "notify": False,
        },
    )
    assert cleared["target_versions"] == [] and cleared["version"] is None


async def test_batch_preview_apply_and_conflict(live: tuple[Client[Any], dict[str, Any]]) -> None:
    client, fixture = live
    created = await create(client, fixture)
    update = {"id": created["id"], "changes": {"subject": "Applied from preview"}}
    preview = await call(client, "bulk_update_work_packages", {"updates": [update]})
    current = await call(client, "get_work_package", {"id": created["id"]})
    assert current["subject"] == created["subject"]
    update["lock_version"] = preview["items"][0]["lock_version"]
    applied = await call(
        client,
        "bulk_update_work_packages",
        {
            "updates": [update],
            "dry_run": False,
            "notify": False,
        },
    )
    assert applied["applied"] == 1
    stale = await call(
        client,
        "bulk_update_work_packages",
        {
            "updates": [update],
            "dry_run": False,
            "notify": False,
        },
    )
    assert stale["applied"] == 0 and stale["items"][0]["error"]["type"] == "conflict"


async def test_permissions_do_not_grant_outsiders_access(
    live: tuple[Client[Any], dict[str, Any]],
) -> None:
    client, fixture = live
    permissions = await call(client, "list_permissions", {"project_id": fixture["project_id"]})
    assert permissions["capability_count"] > 0
    created = await create(client, fixture)
    settings = Settings(_env_file=None, url=fixture["url"], api_key=fixture["outsider_token"])
    async with Client(build_server(settings)) as outsider:
        for tool, args in [
            ("get_work_package", {"id": created["id"]}),
            ("update_work_package", {"id": created["id"], "subject": "Forbidden"}),
        ]:
            result = await outsider.call_tool(tool, args, raise_on_error=False)
            assert result.is_error
            error = json.loads(result.content[0].text)["error"]
            assert error["http_status"] in (403, 404)


async def test_meeting_api_variant(live: tuple[Client[Any], dict[str, Any]]) -> None:
    client, fixture = live
    args = {
        "project_id": fixture["project_id"],
        "title": "Disposable review",
        "start_time": (dt.datetime.now(dt.UTC) + dt.timedelta(days=1)).isoformat(),
        "duration_minutes": 30,
    }
    result = await client.call_tool("create_meeting", args, raise_on_error=False)
    if fixture["core_version"].startswith(("17.8", "18.")):
        assert not result.is_error, result.content
        meeting = result.structured_content
        read = await call(client, "get_meeting", {"meeting_id": meeting["id"]})
        assert read["title"] == args["title"]
        await call(client, "delete_meeting", {"meeting_id": meeting["id"], "confirm": True})
    else:
        assert result.is_error
        error = json.loads(result.content[0].text)["error"]
        assert error["http_status"] in (404, 405)
        assert "version" in error["hint"].lower() or "17." in error["hint"]


def _story_points_accounted_for(result: Any, wanted: int) -> bool:
    """Saved, refused, or flagged in a note: never silently lost."""
    if result.is_error:
        return "story" in str(result.content).lower()
    body = result.structured_content or {}
    return body.get("story_points") == wanted or any(
        "story_points was not saved" in note for note in body.get("notes") or []
    )


async def test_story_points_without_backlogs_are_never_silently_dropped(
    live: tuple[Client[Any], dict[str, Any]],
) -> None:
    # The bootstrap project runs without Backlogs: 14.x drops storyPoints with a 200,
    # 17.x refuses it in the form.
    client, fixture = live
    created_result = await client.call_tool(
        "create_work_package",
        {
            "project": fixture["project_id"],
            "type": str(fixture["type_id"]),
            "subject": "Story points without Backlogs",
            "story_points": 3,
            "notify": False,
        },
        raise_on_error=False,
    )
    assert _story_points_accounted_for(created_result, 3), created_result.content

    created = await create(client, fixture)
    updated = await client.call_tool(
        "update_work_package",
        {"id": created["id"], "story_points": 5, "notify": False},
        raise_on_error=False,
    )
    assert _story_points_accounted_for(updated, 5), updated.content

    preview = await call(
        client,
        "bulk_update_work_packages",
        {"updates": [{"id": created["id"], "changes": {"story_points": 8}}]},
    )
    item = preview["items"][0]
    saved = not updated.is_error and (updated.structured_content or {}).get("story_points") == 5
    flagged = item["status"] == "invalid" or any(
        "story_points will not be saved" in note for note in item["notes"] or []
    )
    assert flagged is not saved, item
