"""FastMCP server assembly (SPEC §3.2, §3.4, §10).

``build_server(settings)`` is the only way a server is created. It is
constructable with **zero environment** — no network, no credential check, no
import-time side effects — because tests and ``--help`` must work on a bare
machine (SPEC §3.4). Anything that needs a live instance happens inside the
lifespan or lazily on first use.

Assembly order:

1. logging configured from settings (stderr, JSON or text);
2. ``FastMCP`` created with the server ``instructions`` (§10) and, when
   ``OPENPROJECT_MCP_AUTH_TOKENS`` is set, the bearer-token verifier that the
   HTTP transport enforces per request (§11);
3. lifespan registered — it creates the pooled client, the metadata cache and
   the :class:`ToolContext` that tools reach via ``_shared.get_tool_context()``;
4. every tool module's ``register(mcp)`` called;
5. tag-based deployment filtering applied (``READ_ONLY``, ``ADMIN_TOOLS``,
   ``DISABLE``, ``DISABLE_TOOLS``), then the ``OPENPROJECT_MCP_PROFILE`` groups.

The tool set is fixed at startup. The one runtime change is
``enable_tool_group``: it re-enables a group hidden by ``PROFILE=core`` for the
calling session only, and emits ``tools/list_changed`` to that session only.
"""

from __future__ import annotations

import asyncio
import difflib
from collections.abc import AsyncGenerator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastmcp import FastMCP

from openproject_mcp import __version__, completions, prompts, resources
from openproject_mcp.auth import StaticBearerVerifier
from openproject_mcp.client.cache import TTLCache
from openproject_mcp.client.http import OpenProjectClient
from openproject_mcp.config import Settings, TransportName, UserCredential
from openproject_mcp.observability import configure_logging, get_logger
from openproject_mcp.schemas import CompactOutputSchemas
from openproject_mcp.tool_meta import ClaudeToolMeta
from openproject_mcp.tools import register_all
from openproject_mcp.tools._shared import (
    CORE_PROFILE_HIDDEN_GROUPS,
    LIFESPAN_KEY,
    MappedToolContexts,
    ToolContext,
    deployment_rules,
    profile_rules,
)

__all__ = [
    "CORE_PROFILE_INSTRUCTIONS",
    "SERVER_INSTRUCTIONS",
    "build_server",
    "disabled_tools_problem",
]

logger = get_logger("server")

SERVER_NAME = "openproject"

SERVER_INSTRUCTIONS = (
    "Manages OpenProject: work packages (search, read, create, update, comments, "
    "attachments), projects, files, git/PR links, time tracking, meetings and "
    "notifications. Ids are discoverable — use search_work_packages, list_projects and "
    "get_project_metadata to turn names into ids before calling anything that consumes "
    "them; never guess an id, a status name or a priority id. list_work_packages returns "
    "open items only unless you pass status_scope; search_work_packages searches all "
    "statuses. Every list result reports total/page/page_size/has_more — page explicitly "
    "rather than assuming you saw everything. Destructive tools require confirm=true and "
    "should be confirmed with the user first. Errors come back as structured JSON with a "
    "hint describing how to correct the call. Some tools are hidden by this server's "
    "configuration (read-only mode, the admin gate, disabled groups); if a description "
    "names a tool that is not in your tool list, tell the user it is disabled on this "
    "server instead of improvising."
)

#: Appended to :data:`SERVER_INSTRUCTIONS` only under ``OPENPROJECT_MCP_PROFILE=core``.
CORE_PROFILE_INSTRUCTIONS = (
    " This server runs the core profile: the "
    + ", ".join(sorted(CORE_PROFILE_HIDDEN_GROUPS))
    + " tool groups are hidden; to use one, call enable_tool_group with the group tag, "
    "then re-read the tool list."
)


def build_lifespan(
    settings: Settings,
    transport: TransportName = "stdio",
    *,
    users: tuple[UserCredential, ...] = (),
) -> Any:
    """Create the lifespan that owns the HTTP client and metadata cache.

    The version probe is *not* run here: it is lazy and cached for an hour
    (SPEC §4.7), so a server can start (and tests can run) without touching the
    network. The first tool that needs it calls ``ctx.probe()``.
    """

    @asynccontextmanager
    async def lifespan(server: FastMCP) -> AsyncGenerator[dict[str, Any]]:
        cache = TTLCache(ttl=settings.cache_ttl)
        logger.info(
            "server starting",
            extra={
                "read_only": settings.read_only,
                "admin_tools": settings.admin_tools,
                "disabled_groups": sorted(settings.disabled_groups) or None,
                "disabled_tools": sorted(settings.disabled_tools) or None,
                "profile": settings.profile,
            },
        )
        async with AsyncExitStack() as stack:
            stack.callback(cache.clear)

            async def create_context(config: Settings) -> ToolContext:
                client = await stack.enter_async_context(OpenProjectClient(config))
                return ToolContext(client=client, cache=cache, settings=config, transport=transport)

            if users:
                contexts: dict[str, ToolContext] = {}
                for index, user in enumerate(users):
                    config = settings.model_copy(update={"api_key": user.api_key})
                    contexts[StaticBearerVerifier.client_id(index)] = await create_context(config)
                yield {LIFESPAN_KEY: MappedToolContexts(contexts)}
            else:
                yield {LIFESPAN_KEY: await create_context(settings)}
        logger.info("server stopped")

    return lifespan


def apply_tag_filters(mcp: FastMCP, settings: Settings, transport: TransportName = "stdio") -> None:
    """Apply deployment filtering by tag (SPEC §3.2, §11).

    * ``OPENPROJECT_MCP_READ_ONLY=1`` drops every ``write``/``destructive``/
      ``admin`` tool.
    * ``admin`` tools stay hidden unless ``OPENPROJECT_MCP_ADMIN_TOOLS=1``.
    * ``OPENPROJECT_MCP_DISABLE=meetings,news`` drops whole group tags to cut
      prompt cost.
    * ``OPENPROJECT_MCP_DISABLE_TOOLS=delete_work_package`` drops single tools
      by name.
    * Over HTTP, file tools whose ``OPENPROJECT_MCP_*_ROOT`` is unset are hidden.
    * ``OPENPROJECT_MCP_PROFILE=core`` hides the module-backed groups.

    These are global and fixed at startup. The one runtime change is
    ``enable_tool_group``, which lifts a ``core``-hidden group for the calling
    session only (re-asserting the first five rules) and emits
    ``tools/list_changed`` to that session only.
    """
    unknown = settings.unknown_disabled_groups
    if unknown:
        logger.warning(
            "OPENPROJECT_MCP_DISABLE names unknown groups; they are ignored",
            extra={"unknown": sorted(unknown)},
        )
    for rule in [*deployment_rules(settings, transport), *profile_rules(settings)]:
        if rule.names:
            mcp.disable(names=set(rule.names), components={"tool"})
        else:
            mcp.disable(tags=set(rule.tags))


def _tool_names(mcp: FastMCP) -> frozenset[str]:
    """Names of the tools ``mcp`` lists right now.

    FastMCP only lists asynchronously and ``build_server`` is synchronous and
    may run inside an event loop, so the listing runs on a helper thread.
    """

    async def names() -> frozenset[str]:
        return frozenset(tool.name for tool in await mcp.list_tools())

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, names()).result()


def _unknown_tools_problem(unknown: frozenset[str], known: frozenset[str]) -> str:
    parts: list[str] = []
    for name in sorted(unknown):
        close = difflib.get_close_matches(name, known, n=1)
        parts.append(f"{name} (did you mean {close[0]}?)" if close else name)
    return (
        "OPENPROJECT_MCP_DISABLE_TOOLS names unknown tools: "
        + ", ".join(parts)
        + " — the server refuses to start so that a typo cannot leave a tool enabled"
    )


def disabled_tools_problem(settings: Settings) -> str | None:
    """The startup problem with ``OPENPROJECT_MCP_DISABLE_TOOLS``, or None.

    Unlike an unknown group in ``OPENPROJECT_MCP_DISABLE`` (a warning), an
    unknown tool name is fatal: the variable exists to remove a specific tool,
    and a misspelt name would silently leave it enabled.
    """
    if not settings.disabled_tools:
        return None
    registry: FastMCP = FastMCP(name=SERVER_NAME)
    register_all(registry)
    known = _tool_names(registry)
    unknown = settings.disabled_tools - known
    return _unknown_tools_problem(unknown, known) if unknown else None


def build_server(
    settings: Settings | None = None, *, transport: TransportName = "stdio"
) -> FastMCP:
    """Build the MCP server.

    Args:
        settings: configuration to use; ``Settings()`` (environment) by default.
        transport: the transport it will serve; ``http`` hides unconfined file tools.

    Returns:
        A configured :class:`FastMCP` instance. Nothing has connected to
        OpenProject yet — that happens when the lifespan runs.

    Raises:
        ValueError: ``OPENPROJECT_MCP_DISABLE_TOOLS`` names a tool that does not exist.
    """
    resolved = settings or Settings()
    configure_logging(resolved)

    # The auth provider only takes effect on the HTTP app (per-request bearer
    # verification, SPEC §11); stdio and the in-memory client transport never
    # consult it. AUTH_TOKENS set but parsing to zero tokens still attaches a
    # verifier, which then rejects every request: never an open endpoint.
    users = resolved.mapped_credentials(transport)
    tokens = tuple(user.bearer_token.get_secret_value() for user in users) or resolved.bearer_tokens
    auth = StaticBearerVerifier(tokens) if users or resolved.auth_tokens is not None else None

    mcp: FastMCP = FastMCP(
        name=SERVER_NAME,
        instructions=SERVER_INSTRUCTIONS
        + (CORE_PROFILE_INSTRUCTIONS if resolved.profile == "core" else ""),
        version=__version__,
        lifespan=build_lifespan(resolved, transport, users=users),
        auth=auth,
        middleware=[CompactOutputSchemas(), ClaudeToolMeta()],
    )
    register_all(mcp)
    if resolved.disabled_tools:
        known = _tool_names(mcp)
        unknown = resolved.disabled_tools - known
        if unknown:
            raise ValueError(_unknown_tools_problem(unknown, known))
    prompts.register(mcp)
    resources.register(mcp)
    completions.register(mcp)
    apply_tag_filters(mcp, resolved, transport)
    return mcp
