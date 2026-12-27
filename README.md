# OpenProject MCP Server

<!-- mcp-name: io.github.kar-thik/openproject-mcp-server -->

[![PyPI](https://img.shields.io/pypi/v/openproject-mcp-server)](https://pypi.org/project/openproject-mcp-server/)
[![CI](https://github.com/kar-thik/openproject-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/kar-thik/openproject-mcp/actions/workflows/ci.yml)
[![openproject-mcp MCP server](https://glama.ai/mcp/servers/kar-thik/openproject-mcp/badges/score.svg)](https://glama.ai/mcp/servers/kar-thik/openproject-mcp)

An MCP ([Model Context Protocol](https://modelcontextprotocol.io/)) server for the
[OpenProject](https://www.openproject.org/) API v3. It gives Claude and any other MCP client
91 tools covering work packages, comments and relations, attachments, git/PR activity, projects,
saved queries, notifications, time tracking, versions, people and memberships, meetings, news,
documents, budgets and reporting — plus 4 report/workflow prompts and 3 resource templates.
Built on FastMCP 4.x and httpx (HTTP/2); speaks MCP 2026-07-28 and the earlier handshake versions.

OpenProject ships an MCP server of its own: it arrived in 17.2 for the Enterprise edition and
is part of the Community edition from 18.0
([admin guide](https://www.openproject.org/docs/system-admin-guide/ai/mcp-server)). This
project is independent of it. It runs outside the instance and needs only the public API v3
and an API key, so it also serves Community instances older than 18.0, and it runs against
any edition.

Design principles, all enforced in code:

- **Structured everything.** Every tool returns a typed model, so clients get an
  `outputSchema` and machine-readable `structuredContent`, not prose. Errors come back as a
  JSON envelope with a stable `type`, the upstream `http_status`, a `message` and a `hint`
  describing how to correct the call.
- **Honest degradation.** OpenProject instances differ by version, installed modules and
  permissions. Tools report what they could not see as in-band notes — a missing module yields
  an empty page with an explanation, never a fake success or a bare traceback.
- **Safe by default.** A read-only mode, admin-gated membership writes, per-group tool
  disabling, a `confirm=true` guard on every destructive tool, TLS always verified, and
  credentials that never appear in logs.
- **Version-adaptive.** Targets OpenProject 14 LTS through 17.x; API differences are detected
  by a lazy, cached feature probe instead of assumptions (see
  [Supported OpenProject versions](#supported-openproject-versions)).

## What it looks like

Two exchanges against a fictional "Website Relaunch" project — every id, name and date below
is invented. You describe the outcome; the model picks the tools, and what comes back to it
is a typed object rather than prose to re-parse.

```text
You         What is still open in Website Relaunch and due by Friday? The checkout
            bug is urgent — raise it and leave a note for whoever owns it.

  →  list_work_packages(project="website-relaunch", status_scope="open",
                        due_before="2026-03-13", sort_by=[["due_date", "asc"]])

     { "items": [
         { "id": 4821, "subject": "Checkout fails on expired coupon codes",
           "type": {"id": 7, "name": "Bug"}, "status": {"id": 7, "name": "In progress"},
           "assignee": {"id": 118, "name": "Dana Okafor"}, "due_date": "2026-03-11" },
         { "id": 4830, "subject": "Move press-kit assets to the new CDN",
           "type": {"id": 1, "name": "Task"}, "status": {"id": 1, "name": "New"},
           "assignee": null, "due_date": "2026-03-13" }],
       "pagination": {"total": 2, "page": 1, "page_size": 20, "has_more": false} }

  →  update_work_package(id=4821, priority="High")
  →  add_work_package_comment(id=4821, comment="Raised to High — it blocks the
                              launch checklist. Dana, can you take a look today?")

Assistant   Two open items are due by Friday. #4821 is High now and the note is on
            its thread; #4830 is due Friday and still has nobody on it.
```

The rows above are abridged: each one also carries `priority`, `project`, `start_date`,
`percentage_done` and `updated_at`, and the envelope keeps `groups`, `sums` and `notes` slots
for the calls that fill them.

The prompt templates cut out the tool round trips: the server reads OpenProject itself and
hands back a finished document rather than instructions to go and fetch one. It arrives
prefaced with a note that the numbers are already computed and must not be recomputed or
embellished.

```text
You         /weekly_report project=website-relaunch

            # WEEKLY REPORT - AGILE SCRUM

            _Generated from live OpenProject data_
            ...
            ## B. EXECUTIVE SUMMARY

            **Progress against the sprint goal:** Not assessed — sprint goal and completion dates are not available

            **Currently closed work updated in the window:**
            1. #4802 - Ship the new pricing page
            2. #4795 - Halve the hero image payload
            ...
            ### Data notes

            - open/closed bucketing uses each status's isClosed flag from
              GET /statuses, not status names; a status this instance renamed
              or translated is still bucketed correctly
```

That last block is the house style: a report says which of its numbers are partial, and a
tool that could not read something returns the gap as a note instead of guessing. The whole
surface is in [Tools](#tools) and [Prompts and resources](#prompts-and-resources).

## Requirements

- Python >= 3.12
- An OpenProject instance, version 14 LTS through 17.x (any edition). OpenProject 18 is not
  tested yet, see [Supported OpenProject versions](#supported-openproject-versions)
- An OpenProject API key: in OpenProject, go to **My account → Access tokens** and generate an
  API token

## Installation

The distribution name is `openproject-mcp-server`. It installs two identical console scripts,
`openproject-mcp-server` and `openproject-mcp`; the long form is canonical (an unrelated PyPI
package also installs a bin named `openproject-mcp`).

Run one-shot with [uv](https://docs.astral.sh/uv/), no install step:

```sh
uvx openproject-mcp-server
```

Or install persistently:

```sh
uv tool install openproject-mcp-server
# or
pip install openproject-mcp-server
```

The minimal configuration is two environment variables:

```sh
export OPENPROJECT_URL=https://openproject.example.com
export OPENPROJECT_API_KEY=your-api-key
```

Validate the configuration without starting the server:

```sh
openproject-mcp-server --check
```

`--check` verifies the configuration and exits; it does not contact your instance. Once
connected through a client, call the `get_instance_info` tool for a live end-to-end check.
When configuration is missing or invalid, the server prints the specific problems to stderr
and exits with code 2 — never a traceback.

### Claude Code

```sh
claude mcp add openproject \
  --env OPENPROJECT_URL=https://openproject.example.com \
  --env OPENPROJECT_API_KEY=your-api-key \
  -- uvx openproject-mcp-server
```

### Claude Desktop and other MCP clients

Add to `claude_desktop_config.json` (or your client's equivalent `mcpServers` config):

```json
{
  "mcpServers": {
    "openproject": {
      "command": "uvx",
      "args": ["openproject-mcp-server"],
      "env": {
        "OPENPROJECT_URL": "https://openproject.example.com",
        "OPENPROJECT_API_KEY": "your-api-key"
      }
    }
  }
}
```

### From source

```sh
git clone https://github.com/kar-thik/openproject-mcp
cd openproject-mcp
uv sync
uv run openproject-mcp-server
```

### Docker over HTTP

The release workflow tags Linux amd64 and arm64 images as
`ghcr.io/kar-thik/openproject-mcp:X.Y.Z`. The workflow does not publish a
`latest` tag. For a checkout or an unreleased version, build locally as shown below.

Pass credentials at runtime. Set `OPENPROJECT_URL`,
`OPENPROJECT_API_KEY` and a separate random `OPENPROJECT_MCP_AUTH_TOKENS` value in
your shell first.

```sh
docker build -t openproject-mcp:local .
docker run --rm -p 127.0.0.1:8000:8000 --read-only --tmpfs /tmp --cap-drop ALL \
  -e OPENPROJECT_URL -e OPENPROJECT_API_KEY -e OPENPROJECT_MCP_AUTH_TOKENS \
  openproject-mcp:local
```

Connect to `http://127.0.0.1:8000/mcp` with the bearer token. For remote clients,
put a TLS reverse proxy in front. Use the container's port 8000 and change the
host port in `-p` as needed. The health check expects a bearer challenge on
`/mcp` and makes no requests to OpenProject. An unauthenticated deployment
will fail this check.

The process runs as UID/GID 10001. For per-user credentials, replace the shared
key and bearer variables with `OPENPROJECT_MCP_USER_KEYS_FILE` and mount that
file read-only where UID 10001 can read it. File tools use paths inside the
container. Mount dedicated directories and set the corresponding roots if you
need them. Keep the upload mount read-only and make the download mount writable.

## Updating or rotating your API token

When a token is regenerated, revoked or invalidated (OpenProject major upgrades can do this —
the symptom is every tool suddenly failing with `authentication_failed` / HTTP 401), generate
a fresh one in OpenProject under **My account → Access tokens** and update it wherever your
key lives:

- **Shell environment (easiest to rotate).** The server reads `OPENPROJECT_API_KEY` straight
  from the OS environment, so you can export it globally — e.g. in `~/.zshenv` — and register
  the server with no `--env` flags at all:

  ```sh
  claude mcp add openproject -- uvx openproject-mcp-server
  ```

  Rotation is then: edit the export, open a fresh terminal, reconnect. The client config
  never contains a secret. (This does not work for GUI apps like Claude Desktop, which don't
  read your shell profile.)
- **Claude Code with `--env`.** The registration stores the key, so replace it:

  ```sh
  claude mcp remove openproject
  claude mcp add openproject \
    --env OPENPROJECT_URL=https://openproject.example.com \
    --env OPENPROJECT_API_KEY=new-key \
    -- uvx openproject-mcp-server
  ```

  Then reconnect via `/mcp` (a running session keeps the old environment until it does).
- **Claude Desktop and other JSON-configured clients.** Edit the `OPENPROJECT_API_KEY` value
  in the client config and restart the client.
- **`.env` file.** Edit the file and restart the server.

Recent OpenProject versions allow several API tokens in parallel, so you can rotate with zero
downtime: create the new token, switch your clients over, then revoke the old one.

## Configuration

Configuration is entirely environment-driven. The table below is the authoritative reference:
the server binds **the names listed here**. Bare, unprefixed names such as
`READ_TIMEOUT` or `API_KEY` are deliberately ignored (a stray variable in your shell cannot
change or break the server), as is any other unknown variable. A `.env` file in the server's
working directory is read with the same names; real environment variables take precedence.
From-source users can start from
[`.env.example`](https://github.com/kar-thik/openproject-mcp/blob/main/.env.example).

| Variable | Default | Purpose |
|---|---|---|
| `OPENPROJECT_URL` | — (required) | Instance root URL, e.g. `https://openproject.example.com`. A trailing `/api/v3` is tolerated and stripped. |
| `OPENPROJECT_API_KEY` | — (required*) | API key from **My account → Access tokens**. Sent as HTTP Basic `apikey:<token>`. |
| `OPENPROJECT_OAUTH_TOKEN` | unset | OAuth bearer token, as an alternative to the API key. *Required alongside an instance URL unless HTTP uses a per-user key file. |
| `OPENPROJECT_MCP_ACCEPT_LANGUAGE` | unset | Sent as the `Accept-Language` header; OpenProject localizes validation messages accordingly. |
| `OPENPROJECT_MCP_CA_BUNDLE` | system trust store | Path to a CA bundle (PEM) for instances behind a private CA. TLS is always verified; there is deliberately no off switch. |
| `OPENPROJECT_MCP_READ_ONLY` | `false` | Serve read tools only: every write, destructive and admin tool is removed at startup. |
| `OPENPROJECT_MCP_ADMIN_TOOLS` | `false` | Expose the three admin-gated membership write tools (hidden by default). |
| `OPENPROJECT_MCP_DISABLE` | empty | Comma-separated group tags to remove whole tool groups at startup (see below). |
| `OPENPROJECT_MCP_DISABLE_TOOLS` | empty | Comma-separated tool names to remove single tools at startup (see below). An unknown name stops the server from starting. |
| `OPENPROJECT_MCP_PROFILE` | `core` | `core` hides the module-backed groups at startup; a client can bring one back with `enable_tool_group` (see below). `full` lists every group. |
| `OPENPROJECT_MCP_INSECURE` | `false` | Allow `--transport http` to start without auth tokens. Local development only. |
| `OPENPROJECT_MCP_DOWNLOAD_DIR` | `./openproject-downloads` | Directory where `download_attachment` writes files (created if missing; default is relative to the server's working directory). |
| `OPENPROJECT_MCP_UPLOAD_ROOT` | unset | When set, `upload_attachment` and `create_work_package(attachment_paths)` read only files beneath this directory; paths and symlinks resolving outside it are refused. A missing directory is created at startup; a relative path resolves against the server's working directory. Recommended for `--transport http`. |
| `OPENPROJECT_MCP_DOWNLOAD_ROOT` | unset | When set, `download_attachment` writes only beneath this directory and saves there by default; a `save_dir` outside it is refused. A missing directory is created at startup; a relative path resolves against the server's working directory. Recommended for `--transport http`. |
| `OPENPROJECT_MCP_MAX_DOWNLOAD_MB` | `100` | Size cap for attachment downloads, in MiB. |
| `OPENPROJECT_MCP_MAX_INLINE_MB` | `10` | Size cap for attachment bytes returned inline by the `openproject://attachment` resource, in MiB (never above the download cap). |
| `OPENPROJECT_MCP_CACHE_TTL` | `300` | TTL in seconds for the metadata cache (statuses, types, priorities, schemas). |
| `OPENPROJECT_MCP_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` (case-insensitive). |
| `OPENPROJECT_MCP_LOG_FORMAT` | `text` | `text` or `json`. Logs always go to stderr (stdout belongs to the stdio transport). |
| `OPENPROJECT_MCP_LOG_BODIES` | `false` | Log request/response bodies — only at DEBUG level, with credentials redacted. Development use only. |
| `OPENPROJECT_MCP_OTEL` | `false` | Export native FastMCP server spans over OTLP/HTTP. Requires the `otel` extra (included in Docker). See [Tracing](#tracing). |
| `OPENPROJECT_MCP_HTTP_HOST` | `127.0.0.1` | Bind address for `--transport http`. |
| `OPENPROJECT_MCP_HTTP_PORT` | `8000` | Port for `--transport http`. |
| `OPENPROJECT_MCP_AUTH_TOKENS` | unset | Comma-separated bearer tokens accepted by `--transport http` (e.g. one per client). Every request must carry `Authorization: Bearer <token>` with one of them; anything else gets a 401. These tokens share the configured upstream account. See [Transports](#transports). |
| `OPENPROJECT_MCP_USER_KEYS_FILE` | unset | HTTP only. Path to a JSON file mapping bearer tokens to individual OpenProject API keys. See [Transports](#transports) for the format. |
| `OPENPROJECT_MCP_CONNECT_TIMEOUT` | `10` | Seconds to wait for a TCP/TLS connection to OpenProject. |
| `OPENPROJECT_MCP_READ_TIMEOUT` | `30` | Seconds to wait for response data. |
| `OPENPROJECT_MCP_WRITE_TIMEOUT` | `60` | Seconds to wait while sending request data (uploads). |
| `OPENPROJECT_MCP_POOL_TIMEOUT` | `5` | Seconds to wait for a free connection from the pool. |
| `OPENPROJECT_MCP_MAX_CONNECTIONS` | `10` | Connection pool size toward OpenProject. |
| `OPENPROJECT_MCP_MAX_RETRIES` | `3` | Retry budget for idempotent requests. |

Secrets (`OPENPROJECT_API_KEY`, `OPENPROJECT_OAUTH_TOKEN`, `OPENPROJECT_MCP_AUTH_TOKENS`) are
held in memory as Pydantic `SecretStr` values and are never written to logs; the
`Authorization` header is redacted in every log record.

### Limiting what the model can do

Five settings shrink the tool surface at startup. The tool list is then fixed for the lifetime
of the process, with one exception: `enable_tool_group` can bring back a group hidden by the
`core` profile, for the calling client (see below for what that means per protocol version).

- `OPENPROJECT_MCP_READ_ONLY=1` serves only the 40 read tools.
- `OPENPROJECT_MCP_ADMIN_TOOLS=1` reveals the three membership write tools
  (`create_membership`, `update_membership`, `delete_membership`); they are hidden by default.
- `OPENPROJECT_MCP_DISABLE` drops whole groups to cut prompt cost, e.g.
  `OPENPROJECT_MCP_DISABLE=meetings,news`. The valid group tags are:
  `work_packages`, `wp_collaboration`, `attachments`, `git_activity`, `projects`, `queries`,
  `notifications`, `time_entries`, `versions`, `people`, `metadata`, `meetings`, `wiki`,
  `documents`, `budgets`, `news`, `reporting` — the same tags that head each section of the
  tool catalog below — plus `meetings_recurring`, a sub-tag of `meetings` that drops only the
  six recurring-meeting tools (`meetings` drops them too).
- `OPENPROJECT_MCP_DISABLE_TOOLS` removes single tools by name, e.g.
  `OPENPROJECT_MCP_DISABLE_TOOLS=delete_work_package,delete_project`. The names are the ones
  in the tool catalog below. A name that matches no tool stops the server from starting
  (`--check` reports it too), so a typo cannot leave a tool enabled. It removes tools only:
  prompts and resources are not affected, and descriptions of other tools may still mention
  a removed tool.
- `OPENPROJECT_MCP_PROFILE` defaults to `core` (since 0.4.0), which hides the module-backed
  groups — `meetings`, `news`, `documents`, `wiki`, `budgets`, `git_activity` and
  `reporting`, plus the two reporting prompts — so a session starts with a smaller tool list.
  Set it to `full` to list every group from the start. When the model needs
  one of them it calls `enable_tool_group`, which restores that group and tells the client to
  re-read its tool list (if yours never does, set `full`). Who sees the restored group depends
  on the client's protocol version, and the result's `scope` field names it:
  - **`session`** — clients on the `initialize` handshake (MCP 2025-11-25 and earlier): that
    MCP session only. Over HTTP a session ends after 30 minutes idle.
  - **`token`** — MCP 2026-07-28 clients over HTTP, which have no session: every connection
    presenting the same bearer token. Give each user their own token in
    `OPENPROJECT_MCP_AUTH_TOKENS` if they should not share a tool list. With
    `OPENPROJECT_MCP_INSECURE` nothing identifies the client, so the call is refused; run
    `full` there (the server warns at startup).
  - **`process`** — MCP 2026-07-28 clients over stdio: the whole server process, which serves
    one client anyway.

  Enabled groups are forgotten after 24 hours idle. `enable_tool_group` never lifts
  `READ_ONLY`, the admin gate, `OPENPROJECT_MCP_DISABLE` or `OPENPROJECT_MCP_DISABLE_TOOLS`; it lives in the `metadata` group,
  so disabling that group removes it.

Independent of all five, every destructive tool (the 13 permanent deletes) requires an
explicit `confirm=true` argument before it acts.

## Transports

- **stdio** (default) — what Claude Code, Claude Desktop and most local MCP clients use.
  Logs go to stderr; stdout carries only the protocol.
- **Streamable HTTP** — `openproject-mcp-server --transport http`. Binds `127.0.0.1:8000` by
  default; override with `--host`/`--port` or `OPENPROJECT_MCP_HTTP_HOST`/
  `OPENPROJECT_MCP_HTTP_PORT`. The HTTP transport refuses to start without authentication
  configured: set `OPENPROJECT_MCP_USER_KEYS_FILE` for per-user access, set `OPENPROJECT_MCP_AUTH_TOKENS` to a comma-separated list of bearer tokens,
  or — for local development only — set `OPENPROJECT_MCP_INSECURE=1`.

  With tokens configured, every HTTP request to the MCP endpoint must carry an
  `Authorization: Bearer <token>` header whose token matches one of the configured values
  (compared in constant time); requests with a missing, malformed or unknown token are
  rejected with a 401 and a `WWW-Authenticate` header. Multiple tokens are supported —
  for example one per client, so each can be revoked independently. Tokens must be ASCII,
  and the endpoint applies no rate limiting, so use long random values — for example
  `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
  `OPENPROJECT_MCP_INSECURE=1` remains a development-only escape hatch that leaves the
  endpoint open without authentication.

  The server does not terminate TLS, so tokens would otherwise cross the network in
  plaintext: keep the default `127.0.0.1` bind, and if you must expose the HTTP transport
  beyond localhost, put it behind a TLS-terminating reverse proxy (for example nginx or
  Caddy).

  **Individual OpenProject accounts.** Set `OPENPROJECT_URL` and
  `OPENPROJECT_MCP_USER_KEYS_FILE` for a multi-user HTTP deployment. The file contains
  one record per client. Give each client its bearer token and store its upstream API key
  on the server. For example:

  ```json
  [
    {"bearer_token": "<random-token-for-alice>", "api_key": "<alice-openproject-api-key>"},
    {"bearer_token": "<random-token-for-bob>", "api_key": "<bob-openproject-api-key>"}
  ]
  ```

  Keep the file readable only by the service account and outside the upload root.
  Leave `OPENPROJECT_API_KEY`, `OPENPROJECT_OAUTH_TOKEN`, `OPENPROJECT_MCP_AUTH_TOKENS`
  and `OPENPROJECT_MCP_INSECURE` unset. Run `openproject-mcp-server --transport http --check`
  to validate the file. Restart after adding, rotating or revoking a token.
  Requests use the mapped account's permissions and credential-scoped cache.

  **Shared OpenProject account.** With `OPENPROJECT_MCP_AUTH_TOKENS`, every client
  acts as the user identified by the server's API key or OAuth token.

  **File tools touch the server's disk.** `upload_attachment`, `create_work_package
  (attachment_paths)` and `download_attachment` read and write paths on the machine running
  the server. Over HTTP they are off until you confine them: `upload_attachment` and
  `attachment_paths` need `OPENPROJECT_MCP_UPLOAD_ROOT`, `download_attachment` needs
  `OPENPROJECT_MCP_DOWNLOAD_ROOT`. Until then the tool is hidden (and `attachment_paths` is
  refused), and the server names the missing variable in a startup warning.

### Tool call audit logs

At `INFO`, each tool handler logs its name, outcome (including cancellation),
duration and `correlation_id` to stderr. Match that ID to upstream requests to
see the method, path and status. Set `OPENPROJECT_MCP_LOG_FORMAT=json` for
machine-readable records. Capture and rotate stderr with your deployment runtime.

Authenticated calls also carry a `client_id` such as `openproject-mcp/token-2`.
The number is the one-based position in the bearer list or per-user key file.
Keep track of configuration changes if you reorder credentials. A shared token
identifies only the shared client. Requests rejected before the tool handler
runs have no tool record. Use OpenProject's activity history for field changes.
Leave debug body logging disabled in production.

### Tracing

Install the optional exporter with `pip install 'openproject-mcp-server[otel]'`.
The Docker image includes it. Tracing defaults to off. To enable it, set these
variables in the server process environment and start the usual CLI command.

```sh
export OPENPROJECT_MCP_OTEL=1
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318
export OTEL_SERVICE_NAME=openproject-mcp-server
```

Use a collector reachable from the server. Inside a container, `localhost`
refers to that container. The HTTP/protobuf exporter appends `/v1/traces` to the
base URL. Set `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` for a complete URL instead.
Use HTTPS for remote collectors. The SDK reads `OTEL_*` from the environment
directly. The application's `.env` loader only handles application settings.
Only `http/protobuf` is supported. `OTEL_EXPORTER_OTLP_TRACES_PROTOCOL` takes
precedence over `OTEL_EXPORTER_OTLP_PROTOCOL`. `--check` verifies the extra,
protocol and collector URL without contacting the collector.

Look up a log record's `trace_id` and `span_id` in your tracing backend. Server
spans include the MCP method, timing and status. Tool handlers add their name,
outcome and correlation ID. The exporter removes request arguments, resource
URIs, session IDs and exception details. The exporter batches spans.
On graceful HTTP shutdown (SIGTERM or Ctrl-C), the server waits up to three
seconds for pending spans to flush. A slow collector can lose the last batch.
For stdio, close stdin or use Ctrl-C to flush pending spans. SIGTERM can drop
them. No trace output goes to stdout.

## Tools

91 tools: 42 read, 46 write and 3 admin-gated writes. The admin tools stay hidden unless
`OPENPROJECT_MCP_ADMIN_TOOLS=1`; the 13 destructive tools additionally require `confirm=true`
on every call. Each section heading names the group tag accepted by
`OPENPROJECT_MCP_DISABLE`.

### Work packages (`work_packages`)

| Tool | Kind | What it does |
|---|---|---|
| `search_work_packages` | Read | Find work packages by text when you do not know their ids. |
| `list_work_packages` | Read | List work packages with structured filters — the workhorse read tool. |
| `get_work_package` | Read | Read one work package in full: description, dates, custom fields, parent and progress. |
| `create_work_package` | Write | Create a work package, validated through OpenProject's own form endpoint first. |
| `update_work_package` | Write | Change any writable field of a work package, with optimistic locking. |
| `bulk_update_work_packages` | Write | Preview or apply up to 50 updates with per-item diffs, validation and conflict results. |
| `delete_work_package` | Write (destructive) | Permanently delete a work package and everything attached to it. |

Batch workflow: call `bulk_update_work_packages(updates=[{"id": 4821,
"changes": {"target_versions": [3, 4]}}])` to preview. Review the returned changes,
then repeat with `dry_run=false` and each item's returned `lock_version` included
in `updates`. Any preflight error prevents the whole batch from writing. A later
conflict can produce partial success; inspect every item and never replay successful
updates. `unknown` means the write may have committed before the response was lost.

### Comments, relations, watchers, reminders (`wp_collaboration`)

| Tool | Kind | What it does |
|---|---|---|
| `list_work_package_comments` | Read | Read the comment thread and change history of a work package. |
| `add_work_package_comment` | Write | Post a comment on a work package. |
| `edit_work_package_comment` | Write | Rewrite the text of an existing work-package comment. |
| `add_work_package_watcher` | Write | Subscribe a user to a work package's notifications. |
| `remove_work_package_watcher` | Write | Unsubscribe a user from a work package's notifications. |
| `create_work_package_relation` | Write | Link two work packages (blocks, follows, duplicates, relates, ...). |
| `update_work_package_relation` | Write | Change an existing relation's type, lag or description. |
| `delete_work_package_relation` | Write (destructive) | Remove the link between two work packages. |
| `toggle_comment_reaction` | Write | React to a work-package comment with an emoji, or take the reaction back. |
| `set_work_package_reminder` | Write | Set, change or clear your personal reminder on a work package. |
| `list_reminders` | Read | List your own upcoming work-package reminders. |
| `execute_custom_action` | Write | Run an instance-defined one-click action on a work package. |

### Attachments and file links (`attachments`)

| Tool | Kind | What it does |
|---|---|---|
| `list_attachments` | Read | List the files attached to one container. |
| `download_attachment` | Read | Download an attachment's bytes to a file on the machine running this server. |
| `upload_attachment` | Write | Attach a local file to a work package, wiki page, meeting, document, budget or comment. |
| `delete_attachment` | Write (destructive) | Permanently delete one attached file from OpenProject. |
| `list_file_links` | Read | List the external-storage files (Nextcloud, OneDrive/SharePoint) linked to a work package. |

### Git and pull requests (`git_activity`)

| Tool | Kind | What it does |
|---|---|---|
| `get_work_package_git_activity` | Read | Show the code behind a work package: commits, pull/merge requests and CI status. |
| `get_github_pull_request` | Read | Read one linked GitHub pull request in full, including its CI check runs. |

### Projects (`projects`)

| Tool | Kind | What it does |
|---|---|---|
| `list_projects` | Read | List projects, filtered server-side, one page at a time. |
| `get_project` | Read | Read one project in full. |
| `create_project` | Write | Create a project, validated through OpenProject's own form endpoint first. |
| `update_project` | Write | Change a project's name, description, visibility, parent, status, archived state or project attributes. |
| `delete_project` | Write (destructive) | Schedule the permanent deletion of a project and everything inside it. |
| `copy_project` | Write | Copy a project — its settings, and optionally its work packages — into a new one. |
| `get_job_status` | Read | Check whether a background job (a project copy, a scheduled deletion) has finished. |
| `set_project_favorite` | Write | Add or remove a project from the authenticated user's favorites (OpenProject 17+). |
| `list_project_phase_definitions` | Read | List the instance-wide phase catalog (Initiating, Planning, ...) with start/finish gates (OpenProject 16.1+). |
| `get_project_phase` | Read | Read one project's phase record; ids come from a work package's `project_phase` reference. |

### Saved queries (`queries`)

| Tool | Kind | What it does |
|---|---|---|
| `list_queries` | Read | List the saved work-package views (queries) this user can open. |
| `run_query` | Read | Run a saved view and get its work packages as they are right now. |
| `save_query` | Write | Save a query and create its sidebar table view. Sharing and starring are optional. |

### Notifications (`notifications`)

| Tool | Kind | What it does |
|---|---|---|
| `list_notifications` | Read | Read the authenticated user's OpenProject inbox. |
| `mark_notifications` | Write | Mark specific notifications read (or unread) in one bulk request. |
| `mark_all_notifications_read` | Write | Mark everything matching the filters as read — the whole inbox by default. |

### Time tracking (`time_entries`)

| Tool | Kind | What it does |
|---|---|---|
| `list_time_entries` | Read | List logged time, filtered server-side, with an optional accurate total. |
| `log_time` | Write | Book time against a work package or a project. |
| `update_time_entry` | Write | Correct an existing time entry. |
| `delete_time_entry` | Write (destructive) | Permanently delete a logged time entry. |

### Versions and sprints (`versions`)

| Tool | Kind | What it does |
|---|---|---|
| `list_versions` | Read | List versions (releases, milestones, sprints) you can assign work packages to. |
| `list_sprints` | Read | List sprints (Scrum timeboxes) you can plan work packages into. |
| `get_sprint` | Read | Read one sprint in full: dates, workspace and lifecycle status. |
| `create_version` | Write | Create a version (release, milestone or sprint) inside a project. |
| `update_version` | Write | Change a version's name, dates, description, status or sharing. |
| `delete_version` | Write (destructive) | Permanently delete a version. |

### People and memberships (`people`)

| Tool | Kind | What it does |
|---|---|---|
| `search_principals` | Read | Find users, groups and placeholder users, and get their ids. |
| `get_user` | Read | Read one user's profile: name, login, email, admin flag and status. |
| `list_memberships` | Read | List who has access to which project, and with which roles. |
| `create_membership` | Admin write | Grant a principal one or more roles in a project. |
| `update_membership` | Admin write | Replace the roles of an existing membership. |
| `delete_membership` | Admin write (destructive) | Revoke a principal's access to a project. |
| `list_roles` | Read | List the roles this instance defines, with their ids. |

The three membership write tools require `OPENPROJECT_MCP_ADMIN_TOOLS=1` (and an OpenProject
account with the Manage members permission).

### Instance metadata and schemas (`metadata`)

| Tool | Kind | What it does |
|---|---|---|
| `get_instance_info` | Read | Check the OpenProject connection and report what this instance supports. |
| `get_project_metadata` | Read | List the ids and names (types, statuses, priorities, ...) that are actually valid on this instance. |
| `get_work_package_schema` | Read | Show which fields a work package of this type accepts in this project. |
| `list_permissions` | Read | List what the authenticated user is allowed to do, globally or in one project. |
| `enable_tool_group` | Read | Re-enable a tool group hidden by `OPENPROJECT_MCP_PROFILE=core` for this session, bearer token or stdio process; never calls OpenProject. |

### Meetings (`meetings`)

The six recurring-meeting tools also carry the `meetings_recurring` tag, so
`OPENPROJECT_MCP_DISABLE=meetings_recurring` drops just them (they need OpenProject 17.4+).

| Tool | Kind | What it does |
|---|---|---|
| `list_meetings` | Read | List meetings: what is coming up, what already ran. |
| `get_meeting` | Read | Read one meeting in full: participants, the agenda, and any recorded outcomes. |
| `create_meeting` | Write | Schedule a meeting in a project and optionally invite participants. |
| `update_meeting` | Write | Change a meeting's title, time, place or invite list — or move its lifecycle state. |
| `delete_meeting` | Write (destructive) | Permanently delete a meeting, together with its agenda and recorded outcomes. |
| `add_meeting_agenda_item` | Write | Add one item to a meeting's agenda, optionally pinned to a work package. |
| `update_meeting_agenda_item` | Write | Edit one agenda item: retitle it, rewrite its notes, retime, reorder or re-link it. |
| `delete_meeting_agenda_item` | Write (destructive) | Permanently delete one agenda item, with any outcomes recorded against it. |
| `add_meeting_outcome` | Write | Record an outcome — a decision, a note, a follow-up ticket — against an agenda item. |
| `update_meeting_outcome` | Write | Correct a recorded outcome's kind, text or linked work package. |
| `delete_meeting_outcome` | Write (destructive) | Permanently delete a recorded outcome from a running meeting's minutes. |
| `list_recurring_meetings` | Read | List recurring meeting series — the repetition rules, not the individual meetings. |
| `get_recurring_meeting` | Read | Read one recurring series in full: the schedule plus its next occurrences. |
| `create_recurring_meeting` | Write | Create a recurring meeting series: a schedule plus a template the occurrences copy. |
| `delete_recurring_meeting` | Write (destructive) | Permanently delete a recurring series: template, schedule, and every occurrence. |
| `init_recurring_meeting_occurrence` | Write | Materialize one occurrence of a series as a real meeting, copied from the template. |
| `cancel_recurring_meeting_occurrence` | Write (destructive) | Cancel one occurrence of a series — skip a slot without touching the schedule. |

### Wiki (`wiki`)

| Tool | Kind | What it does |
|---|---|---|
| `get_wiki_page` | Read | Read a wiki page's identity and project — not its content (API v3 does not expose page bodies). |

### Documents (`documents`)

| Tool | Kind | What it does |
|---|---|---|
| `list_documents` | Read | List the documents visible to you, across every project. |
| `get_document` | Read | Read one document with its full description text. |

### Budgets (`budgets`)

| Tool | Kind | What it does |
|---|---|---|
| `list_budgets` | Read | List a project's budgets — their ids and names, which is all API v3 exposes. |

### News (`news`)

| Tool | Kind | What it does |
|---|---|---|
| `list_news` | Read | List project news — the announcements a team publishes on its project overview. |
| `get_news` | Read | Read one news entry in full, including the markdown body. |
| `create_news` | Write | Publish a news announcement in a project. |
| `update_news` | Write | Correct or rewrite a published news entry. |
| `delete_news` | Write (destructive) | Permanently delete a news entry. |

### Reporting (`reporting`)

| Tool | Kind | What it does |
|---|---|---|
| `get_project_report_data` | Read | Aggregate a status report for one project and date window: exact counts, sampled rows with a drill-down call, and a state per section. |

## Prompts and resources

Report data uses `closed_updated` for currently closed work updated in the requested
window. This replaces the former `closed` field in v0.3.0. It does not establish when
work was completed; sprint health remains unassessed without supporting data.

Four prompt templates render live OpenProject data into ready-to-use briefings:

- **weekly_report** — a weekly status report for one project: currently closed and updated / in progress / planned,
  hours and impediments.
- **daily_standup** — today's standup for one project: yesterday's movement, what is due
  today, and what is blocked.
- **triage_inbox** — groups your unread notifications by reason and suggests actions.
- **groom_backlog** — sweeps a project's open backlog for unassigned, stale and unestimated
  work.

Three resource templates expose OpenProject objects at stable URIs:

- `openproject://work_package/{id}` — one work package as JSON.
- `openproject://project/{identifier}` — one project as JSON (identifier slug or numeric id).
- `openproject://attachment/{id}` — the attachment's bytes with the detected MIME type, up to
  `OPENPROJECT_MCP_MAX_INLINE_MB`.

Clients that support argument completion get suggestions while typing: project
identifiers for the `project` argument of `weekly_report`, `daily_standup` and
`groom_backlog` and for the project resource, and the available locales for
`weekly_report`.

## Supported OpenProject versions

The server targets OpenProject **14 LTS through 17.x**. **OpenProject 18 is not tested yet**
and is not in the compatibility matrix; if you run the server against 18 and something
misbehaves, please open an issue with the output of `get_instance_info`.

Instead of assuming one API dialect, the server probes the instance lazily on first need and
caches the result for an hour. The version-dependent surfaces:

- **Target versions**: work-package details expose `target_versions` on every supported
  instance. Create/update accept a list of version ids (`[]` clears); the schema selects
  `targetVersions` on 17.8+ or a single legacy `version`. The old `version` argument remains
  a single-value alias; do not pass both. On reads it is null for multiple assignments.
- **Internal (private) comments** need OpenProject >= 16. Older servers silently ignore the
  internal flag, so below 16 the server refuses with a clear error rather than posting a
  comment publicly that you asked to keep internal.
- **Emoji reactions** (`toggle_comment_reaction`) need OpenProject >= 16; detected from the
  version, tolerant of a 404 at call time.
- **Project favorites** (`set_project_favorite`) need OpenProject >= 17; same tolerance.
- **Time-entry filters**: the work-package filter is probed (`entityId`, falling back to the
  pre-15.x `workPackage` spelling).
- **Permission contexts** (`list_permissions`): the context prefix is probed (`p{id}`, falling
  back to the `w{id}` spelling introduced in 17.2).
- **Meetings time filter**: OpenProject 17.6 changed the wire dialect; `list_meetings`
  discovers which spelling the instance accepts and caches it.
- **Story points** need the Backlogs module and a type Backlogs treats as a story. 17.x
  refuses `story_points` otherwise; 14.x accepts the write and silently drops the value, so
  the result carries a note saying it was not saved (bulk previews warn before writing).

Features that depend on optional instance modules (meetings, news, documents, budgets, wiki,
backlogs, GitHub/GitLab integration, external storages) degrade honestly when the module is
absent: list tools return an empty page with an in-band note naming the missing module, and
detail tools return a structured error explaining both possible readings of the 404.

## Security

- The API key and OAuth token are held as `SecretStr` and never logged; `Authorization` and
  cookie headers are redacted from every log record. Request/response bodies are only logged
  at DEBUG level with `OPENPROJECT_MCP_LOG_BODIES=1`, for development.
- The `Authorization` header is stripped whenever a redirect leaves the OpenProject origin —
  attachment downloads redirect to presigned object-storage URLs, and the credential must not
  travel there.
- TLS is always verified. Private CAs are supported via `OPENPROJECT_MCP_CA_BUNDLE`; an
  insecure-TLS switch deliberately does not exist.
- Attachment downloads respect OpenProject's virus scanner: quarantined files are never
  fetched and produce a structured `attachment_quarantined` error. Downloads are capped by
  `OPENPROJECT_MCP_MAX_DOWNLOAD_MB`, stored under sanitized file names (directory separators
  and traversal sequences are neutralized), and reported with a SHA-256 of the bytes.
- Destructive tools require `confirm=true` and are annotated so clients can ask the user
  first.
- The HTTP transport refuses to start in authenticated mode without a token list or user key file and
  verifies the `Authorization: Bearer` header on every request — missing or invalid tokens
  are rejected with a 401, and token comparison is constant-time. The server does not
  terminate TLS: keep the default `127.0.0.1` bind, and put a TLS-terminating reverse proxy
  in front if the port must be reachable from anywhere else (see [Transports](#transports)).
  The file roots are shared across clients. Confine the file tools with
  `OPENPROJECT_MCP_UPLOAD_ROOT` / `OPENPROJECT_MCP_DOWNLOAD_ROOT`.
- Downloads are created exclusively (never overwriting an existing file, even under
  concurrent downloads of the same name), and a failed or cancelled transfer removes only
  the file it created.

## Troubleshooting

| Symptom | What it means and what to do |
|---|---|
| Server exits with "cannot start, configuration is incomplete" | Run `openproject-mcp-server --check` and fix the problems it lists; the variable reference is the [Configuration](#configuration) section above. |
| 401 authentication_failed | The API key is wrong, revoked, or belongs to a blocked account. Generate a fresh token under **My account → Access tokens**. |
| 403 permission_denied | The account is authenticated but lacks a role permission for that project, or the relevant module is disabled for it. |
| Empty list plus a note about a missing module | That OpenProject module (meetings, news, documents, ...) is not installed or not enabled in the project — the empty result is the honest answer, not an error. |
| TLS certificate errors | Your instance uses a private CA: point `OPENPROJECT_MCP_CA_BUNDLE` at its PEM bundle. There is no option to disable verification. |
| `--transport http` refuses to start | Set `OPENPROJECT_MCP_USER_KEYS_FILE` for individual accounts, `OPENPROJECT_MCP_AUTH_TOKENS` for a shared account, or `OPENPROJECT_MCP_INSECURE=1` for local development only — see [Transports](#transports). |
| 401 from the MCP HTTP endpoint itself | The request's `Authorization: Bearer <token>` header is missing or does not match a bearer token in the configured list or user key file. Check the client's token for typos; distinct from the upstream `401 authentication_failed` above, which is about the OpenProject API key. |
| Proxies | Standard `HTTPS_PROXY` / `ALL_PROXY` / `NO_PROXY` variables are honored by the underlying HTTP client. |

When reporting an issue, please include your OpenProject version, the output of
`openproject-mcp-server --version`, and the output of `openproject-mcp-server --check`.

## Development

```sh
git clone https://github.com/kar-thik/openproject-mcp
cd openproject-mcp
uv sync --group dev
uv run pytest              # entire suite runs offline (respx-mocked HTTP), no instance needed
uv run ruff check .
uv run ruff format --check .
uv run pyright             # strict mode
```

The default suite stays offline. Opt-in compatibility checks run against fresh official
OpenProject 14.6, 15.5, 16.6, 17.8 and 18.0.3 containers in the Compatibility workflow
(including both single- and multiple-version modes on 17.8). To run one
locally with Docker running:

```sh
uv run python scripts/live_smoke.py --image openproject/openproject:18.0.3
```

The harness seeds a private project, temporary users, custom fields and versions; it tests
through MCP, then removes the container and its volumes. Existing instances and credentials
are not used. Direct pytest runs skip these tests unless `--live-openproject` is supplied
with a disposable fixture file. The
full technical specification lives in
[SPEC.md](https://github.com/kar-thik/openproject-mcp/blob/main/SPEC.md).

Releasing is documented in
[CONTRIBUTING.md](https://github.com/kar-thik/openproject-mcp/blob/main/CONTRIBUTING.md).

## License and trademark

MIT — see [LICENSE](https://github.com/kar-thik/openproject-mcp/blob/main/LICENSE).

This is a community project. It is not affiliated with, endorsed by, or supported by
OpenProject GmbH. "OpenProject" is a trademark of OpenProject GmbH and is used here only to
indicate interoperability.
