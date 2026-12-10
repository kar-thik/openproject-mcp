"""Settings for the OpenProject MCP server (SPEC §14 config surface).

Every knob is an environment variable. Nothing here reads the network or
raises at import time: ``Settings()`` is constructable with zero environment
so that ``--help``, tests and ``build_server()`` all work on a bare machine.
Runtime requirements (a URL, a credential, HTTP-transport auth) are checked
explicitly by :func:`check_runtime_config`, which returns readable problems
instead of tracebacks.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import cached_property
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, TypeAdapter, field_validator
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from openproject_mcp.groups import ALL_GROUPS, CORE_PROFILE_HIDDEN_GROUPS

LogFormat = Literal["text", "json"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
TransportName = Literal["stdio", "http"]
Profile = Literal["full", "core"]

DEFAULT_CACHE_TTL = 300.0
PROBE_CACHE_TTL = 3600.0


class _AliasOnlyEnvSource(EnvSettingsSource):
    """Environment source that reads declared validation aliases only.

    ``populate_by_name=True`` (kept so callers can construct
    ``Settings(url=...)`` with plain field names) also makes pydantic-settings
    read bare field names from the environment: a stray ``READ_TIMEOUT`` or
    ``API_KEY`` in the user's shell would silently populate a field — or crash
    startup when it fails validation. Dropping that fallback pins the
    environment surface to exactly the documented ``OPENPROJECT*`` names
    (SPEC §14).
    """

    def _extract_field_info(
        self, field: FieldInfo, field_name: str, model_config: Mapping[str, Any] | None = None
    ) -> list[tuple[str, str, bool]]:
        # Older supported pydantic-settings versions accept only the first two arguments.
        if model_config is None:
            infos = super()._extract_field_info(field, field_name)
        else:
            infos = super()._extract_field_info(field, field_name, model_config)
        if field.validation_alias is None:
            return infos
        return [info for info in infos if info[0] != field_name]


class _AliasOnlyDotEnvSource(_AliasOnlyEnvSource, DotEnvSettingsSource):
    """``.env`` source with the same alias-only lookup.

    Dropping the field-name fallback is not enough here:
    ``DotEnvSettingsSource.__call__`` re-injects ``.env`` keys that match no
    known env name as *extra* data, and ``extra="ignore"`` only discards them
    after model validation — where ``populate_by_name=True`` would first map a
    bare ``read_timeout`` onto the field. Popping those keys keeps the ``.env``
    surface identical to the shell one.
    """

    def __call__(self) -> dict[str, Any]:
        data = super().__call__()
        for field_name, field in self.settings_cls.model_fields.items():
            if field.validation_alias is not None:
                # ``case_sensitive=False`` lowercases ``.env`` keys, so a bare
                # ``READ_TIMEOUT=…`` line arrives here exactly as ``read_timeout``.
                data.pop(field_name, None)
        return data


class UserCredential(BaseModel):
    """One incoming bearer token and its upstream OpenProject API key."""

    model_config = ConfigDict(extra="forbid")
    bearer_token: SecretStr
    api_key: SecretStr


class Settings(BaseSettings):
    """Environment-driven configuration.

    Field names are snake_case; the environment variable for each field is
    given by its validation alias (SPEC §14). Unknown environment variables
    are ignored.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    # --- connection -----------------------------------------------------
    url: str | None = Field(default=None, validation_alias="OPENPROJECT_URL")
    api_key: SecretStr | None = Field(default=None, validation_alias="OPENPROJECT_API_KEY")
    oauth_token: SecretStr | None = Field(default=None, validation_alias="OPENPROJECT_OAUTH_TOKEN")
    accept_language: str | None = Field(
        default=None, validation_alias="OPENPROJECT_MCP_ACCEPT_LANGUAGE"
    )
    ca_bundle: Path | None = Field(default=None, validation_alias="OPENPROJECT_MCP_CA_BUNDLE")

    # --- deployment blast radius ---------------------------------------
    read_only: bool = Field(default=False, validation_alias="OPENPROJECT_MCP_READ_ONLY")
    admin_tools: bool = Field(default=False, validation_alias="OPENPROJECT_MCP_ADMIN_TOOLS")
    disable: str = Field(default="", validation_alias="OPENPROJECT_MCP_DISABLE")
    disable_tools: str = Field(default="", validation_alias="OPENPROJECT_MCP_DISABLE_TOOLS")
    profile: Profile = Field(default="core", validation_alias="OPENPROJECT_MCP_PROFILE")
    insecure: bool = Field(default=False, validation_alias="OPENPROJECT_MCP_INSECURE")

    # --- files ----------------------------------------------------------
    download_dir: Path | None = Field(default=None, validation_alias="OPENPROJECT_MCP_DOWNLOAD_DIR")
    #: Opt-in confinement for the file tools (SPEC §7.3): when set, uploads read
    #: and downloads write only beneath these directories.
    upload_root: Path | None = Field(default=None, validation_alias="OPENPROJECT_MCP_UPLOAD_ROOT")
    download_root: Path | None = Field(
        default=None, validation_alias="OPENPROJECT_MCP_DOWNLOAD_ROOT"
    )
    max_download_mb: int = Field(
        default=100, ge=1, validation_alias="OPENPROJECT_MCP_MAX_DOWNLOAD_MB"
    )
    #: Cap for bytes returned inline (the attachment resource), which are held in
    #: memory and base64-encoded rather than streamed to disk.
    max_inline_mb: int = Field(default=10, ge=1, validation_alias="OPENPROJECT_MCP_MAX_INLINE_MB")

    # --- caching --------------------------------------------------------
    cache_ttl: float = Field(
        default=DEFAULT_CACHE_TTL, ge=0, validation_alias="OPENPROJECT_MCP_CACHE_TTL"
    )

    # --- observability --------------------------------------------------
    log_level: LogLevel = Field(default="INFO", validation_alias="OPENPROJECT_MCP_LOG_LEVEL")
    log_format: LogFormat = Field(default="text", validation_alias="OPENPROJECT_MCP_LOG_FORMAT")
    log_bodies: bool = Field(default=False, validation_alias="OPENPROJECT_MCP_LOG_BODIES")
    otel: bool = Field(default=False, validation_alias="OPENPROJECT_MCP_OTEL")

    # --- HTTP transport (streamable HTTP; see SPEC §3.3 / §11) ----------
    http_host: str = Field(default="127.0.0.1", validation_alias="OPENPROJECT_MCP_HTTP_HOST")
    http_port: int = Field(default=8000, validation_alias="OPENPROJECT_MCP_HTTP_PORT")
    auth_tokens: SecretStr | None = Field(
        default=None, validation_alias="OPENPROJECT_MCP_AUTH_TOKENS"
    )
    user_keys_file: Path | None = Field(
        default=None, validation_alias="OPENPROJECT_MCP_USER_KEYS_FILE"
    )

    # --- timeouts (SPEC §4.1) -------------------------------------------
    connect_timeout: float = Field(
        default=10.0, gt=0, validation_alias="OPENPROJECT_MCP_CONNECT_TIMEOUT"
    )
    read_timeout: float = Field(default=30.0, gt=0, validation_alias="OPENPROJECT_MCP_READ_TIMEOUT")
    write_timeout: float = Field(
        default=60.0, gt=0, validation_alias="OPENPROJECT_MCP_WRITE_TIMEOUT"
    )
    pool_timeout: float = Field(default=5.0, gt=0, validation_alias="OPENPROJECT_MCP_POOL_TIMEOUT")
    max_connections: int = Field(
        default=10, gt=0, validation_alias="OPENPROJECT_MCP_MAX_CONNECTIONS"
    )
    max_retries: int = Field(default=3, ge=1, validation_alias="OPENPROJECT_MCP_MAX_RETRIES")

    def mapped_credentials(self, transport: TransportName) -> tuple[UserCredential, ...]:
        if self.user_keys_file is None:
            return ()
        if (
            transport != "http"
            or self.auth_tokens is not None
            or self.insecure
            or self.has_credential
        ):
            raise ValueError(
                "OPENPROJECT_MCP_USER_KEYS_FILE requires HTTP with shared credentials, "
                "AUTH_TOKENS and INSECURE unset."
            )
        return self._user_credentials

    @cached_property
    def _user_credentials(self) -> tuple[UserCredential, ...]:
        """Read one snapshot for CLI validation, bearer verification and upstream routing."""
        assert self.user_keys_file is not None
        path = self.user_keys_file.expanduser().resolve()
        if self.upload_root and path.is_relative_to(self.upload_root.expanduser().resolve()):
            raise ValueError("OPENPROJECT_MCP_USER_KEYS_FILE must be outside the upload root.")
        try:
            entries = TypeAdapter(list[UserCredential]).validate_json(path.read_bytes())
        except (ValueError, OSError):
            raise ValueError(
                "Cannot read valid credential records from OPENPROJECT_MCP_USER_KEYS_FILE."
            ) from None
        tokens = [entry.bearer_token.get_secret_value() for entry in entries]
        if (
            not entries
            or len(set(tokens)) != len(entries)
            or any(not t.isascii() or not t.isprintable() or " " in t or not t for t in tokens)
            or any(not entry.api_key.get_secret_value().strip() for entry in entries)
        ):
            raise ValueError(
                "User key records require unique ASCII bearer tokens and nonempty API keys."
            )
        return tuple(entries)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Swap the environment and ``.env`` sources for alias-only variants."""
        if isinstance(dotenv_settings, DotEnvSettingsSource):
            dotenv: PydanticBaseSettingsSource = _AliasOnlyDotEnvSource(
                settings_cls,
                env_file=dotenv_settings.env_file,
                env_file_encoding=dotenv_settings.env_file_encoding,
            )
        else:  # pragma: no cover — pydantic-settings always passes one
            dotenv = _AliasOnlyDotEnvSource(settings_cls)
        return (
            init_settings,
            _AliasOnlyEnvSource(settings_cls),
            dotenv,
            file_secret_settings,
        )

    @field_validator("url", mode="after")
    @classmethod
    def _normalize_url(cls, value: str | None) -> str | None:
        """Accept the instance root with or without a trailing ``/api/v3``."""
        if value is None:
            return None
        cleaned = value.strip().rstrip("/")
        if not cleaned:
            return None
        for suffix in ("/api/v3", "/api/v3/"):
            if cleaned.endswith(suffix):
                cleaned = cleaned[: -len(suffix)].rstrip("/")
        return cleaned

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("log_format", mode="before")
    @classmethod
    def _lower_log_format(cls, value: object) -> object:
        return value.lower() if isinstance(value, str) else value

    @field_validator("profile", mode="before")
    @classmethod
    def _lower_profile(cls, value: object) -> object:
        return value.lower() if isinstance(value, str) else value

    @property
    def api_base_url(self) -> str:
        """Base URL for every API call, e.g. ``https://op.example.com/api/v3``."""
        if not self.url:
            raise ValueError("OPENPROJECT_URL is not configured")
        return f"{self.url}/api/v3"

    @property
    def disabled_groups(self) -> frozenset[str]:
        """Group tags dropped at startup (``OPENPROJECT_MCP_DISABLE=meetings,news``)."""
        return frozenset(part.strip() for part in self.disable.split(",") if part.strip())

    @property
    def disabled_tools(self) -> frozenset[str]:
        """Tool names dropped at startup
        (``OPENPROJECT_MCP_DISABLE_TOOLS=delete_work_package,delete_project``)."""
        return frozenset(part.strip() for part in self.disable_tools.split(",") if part.strip())

    @property
    def profile_hidden_groups(self) -> frozenset[str]:
        """Group tags hidden at startup by ``OPENPROJECT_MCP_PROFILE=core``.

        Unlike :attr:`disabled_groups`, a session can bring these back with the
        ``enable_tool_group`` tool.
        """
        return CORE_PROFILE_HIDDEN_GROUPS if self.profile == "core" else frozenset()

    @property
    def unknown_disabled_groups(self) -> frozenset[str]:
        """``OPENPROJECT_MCP_DISABLE`` entries that name no group (likely typos)."""
        return self.disabled_groups - ALL_GROUPS

    @property
    def has_credential(self) -> bool:
        return bool(self.api_key or self.oauth_token)

    @property
    def credential_secret(self) -> str | None:
        """The raw credential, used only for cache scoping and auth construction."""
        if self.api_key is not None:
            return self.api_key.get_secret_value()
        if self.oauth_token is not None:
            return self.oauth_token.get_secret_value()
        return None

    @property
    def max_download_bytes(self) -> int:
        return self.max_download_mb * 1024 * 1024

    @property
    def max_inline_bytes(self) -> int:
        """The inline cap, never above the download cap."""
        return min(self.max_inline_mb, self.max_download_mb) * 1024 * 1024

    @property
    def bearer_tokens(self) -> tuple[str, ...]:
        """Parsed HTTP bearer tokens (SPEC §11); raw secret material, never log.

        ``OPENPROJECT_MCP_AUTH_TOKENS`` is split on commas, surrounding
        whitespace is stripped and empty entries are dropped, so ``"alpha,
        beta,"`` yields exactly ``("alpha", "beta")``. Unset — or set but
        containing no tokens — parses to ``()``.
        """
        if self.auth_tokens is None:
            return ()
        raw = self.auth_tokens.get_secret_value()
        return tuple(part.strip() for part in raw.split(",") if part.strip())


def check_runtime_config(settings: Settings, transport: TransportName) -> list[str]:
    """Return human-readable configuration problems, empty when good to run.

    Kept separate from validation so the server object stays constructable
    with zero environment (SPEC §3.4) while the CLI can still refuse to start
    with a clean message instead of a traceback.
    """
    problems: list[str] = []
    if not settings.url:
        problems.append(
            "OPENPROJECT_URL is not set — point it at your instance root, "
            "e.g. https://openproject.example.com"
        )
    elif not settings.url.startswith(("http://", "https://")):
        problems.append(
            f"OPENPROJECT_URL must start with http:// or https:// (got {settings.url!r})"
        )
    if settings.user_keys_file is not None:
        try:
            settings.mapped_credentials(transport)
        except ValueError as exc:
            problems.append(str(exc))
    elif not settings.has_credential:
        problems.append(
            "OPENPROJECT_API_KEY is not set — create an API key under "
            "'My account → Access tokens' in OpenProject "
            "(or set OPENPROJECT_OAUTH_TOKEN for bearer auth)"
        )
    if settings.ca_bundle is not None and not settings.ca_bundle.exists():
        problems.append(f"OPENPROJECT_MCP_CA_BUNDLE does not exist: {settings.ca_bundle}")
    if (
        transport == "http"
        and not settings.insecure
        and settings.auth_tokens is None
        and settings.user_keys_file is None
    ):
        problems.append(
            "HTTP transport requires authentication: set OPENPROJECT_MCP_USER_KEYS_FILE or "
            "OPENPROJECT_MCP_AUTH_TOKENS "
            "(comma-separated bearer tokens) or, for local development only, "
            "OPENPROJECT_MCP_INSECURE=1"
        )
    if transport == "http" and settings.auth_tokens is not None and not settings.bearer_tokens:
        problems.append(
            "OPENPROJECT_MCP_AUTH_TOKENS is set but contains no tokens — "
            "provide at least one non-empty bearer token (or unset it and use "
            "OPENPROJECT_MCP_INSECURE=1, local development only)"
        )
    # A missing root is created at startup (see create_file_roots); only a path
    # that exists as something else is a problem here.
    for name, root in _file_roots(settings):
        if root.exists() and not root.is_dir():
            problems.append(f"{name} must be a directory, but it is a file: {root}")
    if (
        settings.download_root is not None
        and settings.download_dir is not None
        and not settings.download_dir.expanduser()
        .resolve()
        .is_relative_to(settings.download_root.expanduser().resolve())
    ):
        problems.append(
            "OPENPROJECT_MCP_DOWNLOAD_DIR must lie inside OPENPROJECT_MCP_DOWNLOAD_ROOT "
            f"({settings.download_dir} is outside {settings.download_root})"
        )
    return problems


def _file_roots(settings: Settings) -> list[tuple[str, Path]]:
    """The configured file roots as ``(variable name, expanded path)``."""
    return [
        (name, root.expanduser())
        for name, root in (
            ("OPENPROJECT_MCP_UPLOAD_ROOT", settings.upload_root),
            ("OPENPROJECT_MCP_DOWNLOAD_ROOT", settings.download_root),
        )
        if root is not None
    ]


def missing_file_roots(settings: Settings) -> list[tuple[str, Path]]:
    """Configured file roots that do not exist yet, as ``(variable name, path)``."""
    return [(name, root) for name, root in _file_roots(settings) if not root.exists()]


def create_file_roots(settings: Settings) -> list[str]:
    """Create the configured file roots that are missing, parents included.

    A client that sets a root in a per-project configuration would otherwise
    fail on every fresh clone, where the folder is not committed. A relative
    path resolves against the server's working directory.

    Returns:
        Human-readable problems for roots that could not be created, empty when
        every configured root is now a directory.
    """
    problems: list[str] = []
    for name, root in _file_roots(settings):
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            reason = exc.strerror or type(exc).__name__
            problems.append(f"{name} could not be created: {root} ({reason})")
    return problems


def runtime_warnings(settings: Settings, transport: TransportName) -> list[str]:
    """Return configuration that runs but deserves a loud warning at startup."""
    warnings: list[str] = []
    if transport == "http":
        unset = [
            name
            for name, root in (
                ("OPENPROJECT_MCP_UPLOAD_ROOT", settings.upload_root),
                ("OPENPROJECT_MCP_DOWNLOAD_ROOT", settings.download_root),
            )
            if root is None
        ]
        if unset:
            warnings.append(
                f"{' and '.join(unset)} not set: over HTTP the file tools that need them are "
                "hidden (upload_attachment and create_work_package(attachment_paths) need the "
                "upload root, download_attachment the download root)."
            )
        if (
            settings.auth_tokens is None
            and settings.user_keys_file is None
            and settings.profile == "core"
        ):
            warnings.append(
                "OPENPROJECT_MCP_INSECURE with OPENPROJECT_MCP_PROFILE=core: clients on MCP "
                "2026-07-28 cannot call enable_tool_group without a bearer token to scope it "
                "to, so the core-hidden groups stay hidden for them. Set "
                "OPENPROJECT_MCP_PROFILE=full or OPENPROJECT_MCP_AUTH_TOKENS."
            )
    return warnings
