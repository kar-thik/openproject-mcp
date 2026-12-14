"""Compact output models (SPEC §5.2, §6.2, §9.3).

These are the shapes tools return. Two rules govern everything here:

* **Refs are ``{id, name}``.** hrefs are an implementation detail of
  ``client/hal.py`` and never appear in output.
* **Every projection carries its own ``id``**, so a sibling tool can consume it
  (activity ids, relation ids, attachment ids…).

The universal list envelope (:class:`ListEnvelope`) is generic: parameterize it
per tool (``ListEnvelope[WorkPackageRow]``) and FastMCP derives the
``outputSchema`` from it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field

from openproject_mcp.client import hal
from openproject_mcp.client.filters import to_snake_name

__all__ = [
    "CUSTOM_FIELD_TYPE_NAMES",
    "CustomFieldValue",
    "ErrorDetail",
    "ErrorEnvelope",
    "Group",
    "ListEnvelope",
    "Pagination",
    "Ref",
    "RelationRow",
    "TruncatedList",
    "WorkPackageDetail",
    "WorkPackageRow",
    "custom_field_type_name",
    "custom_field_values",
]

#: Schema type → the one vocabulary custom-field types are surfaced in. Both
#: ``get_work_package`` and ``get_work_package_schema`` speak it, so a type read
#: from one can be matched against the other.
CUSTOM_FIELD_TYPE_NAMES: dict[str, str] = {
    "CustomOption": "list",
    "User": "user",
    "Group": "group",
    "Principal": "principal",
    "Version": "version",
    "Project": "project",
    "Category": "category",
    "String": "string",
    "Text": "text",
    "Formattable": "text",
    "Int": "integer",
    "Integer": "integer",
    "Float": "float",
    "Boolean": "boolean",
    "Date": "date",
    "DateTime": "date_time",
    "Duration": "duration",
    "Link": "link",
}


def custom_field_type_name(raw: Any) -> str | None:
    """Normalize an API schema type to the custom-field vocabulary.

    ``"String"`` → ``"string"``, ``"[]User"`` → ``"user"`` (the ``[]`` marks a
    multi-value field, which the values themselves already show), and anything
    this instance invented falls back to snake_case rather than being dropped.
    """
    if not isinstance(raw, str) or not raw:
        return None
    base = raw[2:] if raw.startswith("[]") else raw
    if not base:
        return None
    return CUSTOM_FIELD_TYPE_NAMES.get(base, to_snake_name(base))


class Ref(BaseModel):
    """A reference to another resource. Canonical output shape."""

    model_config = ConfigDict(extra="forbid")

    id: int | str | None = Field(default=None, description="Resource id.")
    name: str | None = Field(default=None, description="Human-readable name.")

    @classmethod
    def from_hal(cls, payload: Mapping[str, Any] | None, key: str) -> Ref | None:
        """Build a Ref from ``payload["_links"][key]``; ``None`` when unset."""
        resolved = hal.ref(payload, key)
        if resolved is None:
            return None
        return cls(id=resolved.id, name=resolved.name)

    @classmethod
    def list_from_hal(cls, payload: Mapping[str, Any] | None, key: str) -> list[Ref]:
        return [Ref(id=item.id, name=item.name) for item in hal.refs(payload, key)]


class Pagination(BaseModel):
    """Pagination facts for every list result (guarantee G1)."""

    total: int = Field(description="Total matching records on the server.")
    page: int = Field(description="1-based page number of this result.")
    page_size: int = Field(description="Records requested per page.")
    has_more: bool = Field(description="True when further pages exist.")


class Group(BaseModel):
    """A server-side group bucket, computed over the full filtered set."""

    value: str | None = Field(default=None, description="Group value, e.g. a status name.")
    count: int = Field(default=0, description="Records in this group across all pages.")
    sums: dict[str, float] | None = Field(
        default=None, description="Per-group sums when show_sums was requested."
    )


class ListEnvelope[ItemT](BaseModel):
    """The one list shape every list tool returns.

    Small fetched-in-full collections use the same envelope with
    ``has_more: false`` — one shape everywhere.
    """

    items: list[ItemT] = Field(
        default_factory=cast("Callable[[], list[ItemT]]", list),
        description="The page of results.",
    )
    pagination: Pagination = Field(description="Total/page/page_size/has_more.")
    groups: list[Group] | None = Field(
        default=None, description="Present only when group_by was requested."
    )
    sums: dict[str, float] | None = Field(
        default=None, description="Present only when show_sums was requested."
    )
    notes: list[str] | None = Field(
        default=None,
        description="Degradation markers: capped aggregations, unavailable modules, …",
    )


class TruncatedList[ItemT](BaseModel):
    """A capped include: the first N items plus an honest marker."""

    items: list[ItemT] = Field(
        default_factory=cast("Callable[[], list[ItemT]]", list),
        description="Items included (capped).",
    )
    truncated: bool = Field(default=False, description="True when items were dropped.")
    total: int = Field(default=0, description="Total available items.")
    more_via: str | None = Field(default=None, description="Tool call that returns the full list.")


class CustomFieldValue(BaseModel):
    """Canonical custom-field read shape."""

    key: str = Field(description="Wire key, e.g. 'customField12'.")
    name: str | None = Field(default=None, description="Display name, e.g. 'Severity'.")
    type: str | None = Field(default=None, description="Schema type, e.g. 'list', 'string'.")
    value: Any = Field(default=None, description="Scalar value or resolved name(s).")
    value_ids: list[int | str] | None = Field(
        default=None, description="Ids for list/user/version custom fields."
    )


def _is_custom_field_key(key: str) -> bool:
    # Strictly customField<digits>: OpenProject also ships a plural
    # ``_links.customFields`` settings link on work packages, which is not a field.
    digits = key[len("customField") :]
    return key.startswith("customField") and digits.isdigit()


def _custom_field_order(key: str) -> tuple[int, str]:
    digits = key[len("customField") :]
    return (int(digits), key) if digits.isdigit() else (10**9, key)


def custom_field_values(
    payload: Mapping[str, Any], schema: Mapping[str, Any] | None
) -> list[CustomFieldValue]:
    """Canonical custom-field read shape (SPEC §6.2.1).

    Shared by work packages and projects (project attributes are custom fields
    on the project resource). Only fields that actually carry a value are
    returned — empty custom fields would otherwise cost tokens on every read.
    Without a ``schema`` the values still come back, just without ``name`` and
    ``type``.
    """
    raw_links = hal.as_object(payload.get("_links"))
    links: Mapping[str, Any] = raw_links if raw_links is not None else {}
    link_keys = {key for key in links if _is_custom_field_key(key)}
    attribute_keys = {key for key in payload if _is_custom_field_key(key)}

    values: list[CustomFieldValue] = []
    for key in sorted(attribute_keys | link_keys, key=_custom_field_order):
        entry = hal.as_object(schema.get(key)) if schema is not None else None
        name = entry.get("name") if entry is not None else None

        value: Any = None
        value_ids: list[int | str] | None = None

        if key in link_keys:
            raw_link = links[key]
            if hal.as_object(raw_link) is None and hal.as_array(raw_link) is not None:
                resolved = hal.refs(payload, key)
                if resolved:
                    value = [item.name for item in resolved]
                    value_ids = [item.id for item in resolved if item.id is not None]
            else:
                single = hal.ref(payload, key)
                if single is not None:
                    value = single.name
                    value_ids = [single.id] if single.id is not None else None
        else:
            raw = payload.get(key)
            value = hal.formattable(raw) if hal.as_object(raw) is not None else raw

        if value is None and not value_ids:
            continue
        values.append(
            CustomFieldValue(
                key=key,
                name=name if isinstance(name, str) else None,
                type=custom_field_type_name(entry.get("type")) if entry is not None else None,
                value=value,
                value_ids=value_ids or None,
            )
        )
    return values


class WorkPackageRow(BaseModel):
    """Compact work-package row for list results."""

    id: int | str | None = Field(default=None, description="Work package id.")
    display_id: str | None = Field(
        default=None,
        description="Human-facing id as the instance renders it. Matches the numeric id "
        "unless the instance uses semantic identifiers (17.x, e.g. 'PROJ-42'); null when "
        "the instance predates it.",
    )
    subject: str | None = Field(default=None, description="Subject line.")
    type: Ref | None = Field(default=None, description="Work package type.")
    status: Ref | None = Field(default=None, description="Status.")
    priority: Ref | None = Field(default=None, description="Priority.")
    assignee: Ref | None = Field(default=None, description="Assigned user or group.")
    project: Ref | None = Field(default=None, description="Owning project.")
    start_date: str | None = Field(default=None, description="ISO date (YYYY-MM-DD).")
    due_date: str | None = Field(default=None, description="ISO date (YYYY-MM-DD).")
    percentage_done: int | None = Field(default=None, description="Progress, 0-100.")
    updated_at: str | None = Field(default=None, description="ISO 8601 UTC timestamp.")

    @classmethod
    def from_hal(cls, element: Mapping[str, Any]) -> WorkPackageRow:
        """Project one HAL work package onto the compact row.

        The single construction site: list, search, query results, children and
        the detail projections all go through it, so a row means the same thing
        whichever tool produced it.
        """
        display_id = element.get("displayId")
        return WorkPackageRow(
            id=hal.self_id(element),
            display_id=display_id if isinstance(display_id, str) else None,
            subject=element.get("subject"),
            type=Ref.from_hal(element, "type"),
            status=Ref.from_hal(element, "status"),
            priority=Ref.from_hal(element, "priority"),
            assignee=Ref.from_hal(element, "assignee"),
            project=Ref.from_hal(element, "project"),
            start_date=element.get("startDate"),
            due_date=element.get("dueDate"),
            percentage_done=element.get("percentageDone"),
            updated_at=element.get("updatedAt"),
        )


class RelationRow(BaseModel):
    """One work-package relation.

    The two endpoints that produce relations — the ``relations`` include of
    ``get_work_package`` and the relation write tools — return this same shape.
    ``from_work_package``/``to_work_package`` are spelled out because the wire's
    ``from``/``to`` read as prepositions rather than as the two ends of an edge.
    """

    id: int | str | None = Field(
        default=None,
        description="Relation id. Pass it to update_work_package_relation or "
        "delete_work_package_relation — it is not a work package id.",
    )
    type: str | None = Field(
        default=None,
        description="Relation type as OpenProject stored it, read from the 'from' work package "
        "(e.g. 'follows' means 'from' is scheduled after 'to').",
    )
    reverse_type: str | None = Field(
        default=None,
        description="The same relation read from the 'to' work package: 'follows' <-> 'precedes', "
        "'blocks' <-> 'blocked', 'relates' <-> 'relates'.",
    )
    from_work_package: Ref | None = Field(
        default=None, description="Work package the relation starts at."
    )
    to_work_package: Ref | None = Field(
        default=None, description="Work package the relation points to."
    )
    lag: int | None = Field(
        default=None,
        description="Working days kept between the predecessor and the successor. Only "
        "follows/precedes relations carry one; null everywhere else.",
    )
    description: str | None = Field(
        default=None, description="Free-text note stored on the relation; null when unset."
    )

    @classmethod
    def from_hal(cls, element: Mapping[str, Any]) -> RelationRow:
        """Project one HAL relation resource onto the row."""
        lag = element.get("lag")
        return RelationRow(
            id=hal.self_id(element),
            type=element.get("type") if isinstance(element.get("type"), str) else None,
            reverse_type=(
                element.get("reverseType") if isinstance(element.get("reverseType"), str) else None
            ),
            from_work_package=Ref.from_hal(element, "from"),
            to_work_package=Ref.from_hal(element, "to"),
            lag=None if isinstance(lag, bool) or not isinstance(lag, int) else lag,
            description=hal.formattable(element.get("description")),
        )


class WorkPackageDetail(WorkPackageRow):
    """Full work-package detail: the row plus text and relations."""

    description: str | None = Field(
        default=None, description="Description as markdown (raw); html is dropped."
    )
    author: Ref | None = Field(default=None, description="Creating user.")
    responsible: Ref | None = Field(default=None, description="Accountable user.")
    version: Ref | None = Field(
        default=None,
        description="Legacy alias: the sole target version, or null for zero/multiple.",
    )
    target_versions: list[Ref] = Field(
        default_factory=list[Ref],
        description="All target versions; legacy instances yield zero or one.",
    )
    sprint: Ref | None = Field(
        default=None,
        description="The sprint the work package is planned in; null when unassigned.",
    )
    category: Ref | None = Field(default=None, description="Category.")
    parent: Ref | None = Field(default=None, description="Parent work package.")
    project_phase: Ref | None = Field(
        default=None,
        description="Project phase this work package sits in (16.1+, only when phases are "
        "active in the project and visible to this user); details via get_project_phase.",
    )
    estimated_hours: float | None = Field(default=None, description="Estimate in hours.")
    spent_hours: float | None = Field(default=None, description="Logged time in hours.")
    story_points: int | None = Field(default=None, description="Story points.")
    remaining_hours: float | None = Field(default=None, description="Remaining work in hours.")
    created_at: str | None = Field(default=None, description="ISO 8601 UTC timestamp.")
    lock_version: int | None = Field(
        default=None, description="Optimistic-locking version; pass to update_work_package."
    )
    custom_fields: list[CustomFieldValue] = Field(
        default_factory=list[CustomFieldValue],
        description="Always a list; empty when none are set.",
    )
    available: dict[str, bool] | None = Field(
        default=None,
        description="Feature availability for this WP: dev links, meetings, files.",
    )
    notes: list[str] | None = Field(default=None, description="Degradation notes for this result.")


class ErrorDetail(BaseModel):
    """The body of the structured tool error."""

    model_config = ConfigDict(extra="allow")

    type: str = Field(description="Taxonomy member, e.g. 'validation_failed'.")
    http_status: int | None = Field(default=None, description="Upstream HTTP status, if any.")
    error_identifier: str | None = Field(
        default=None, description="OpenProject error identifier urn, when provided."
    )
    message: str = Field(description="What went wrong, in plain language.")
    violations: list[dict[str, str]] | None = Field(
        default=None, description="Field-level problems: [{attribute, message}]."
    )
    hint: str | None = Field(default=None, description="How to fix it (always English).")


class ErrorEnvelope(BaseModel):
    """``{"error": {...}}`` — the text content of every failed tool call."""

    error: ErrorDetail
