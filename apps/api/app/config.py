"""Application settings.

Everything configurable flows through :data:`settings`; never read ``os.environ``
directly elsewhere. In production the app refuses to boot with unset/placeholder
secrets (see :meth:`Settings.validate_production_secrets`).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
import tempfile
import warnings
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["dev", "test", "production"]

_PLACEHOLDER_SECRETS = {"", "change-me", "dev-insecure-change-me", "changeme", "secret"}
#: The object store password every MinIO install starts with.
_DEFAULT_S3_SECRETS = {"minioadmin"}
_KEK_BYTES = 32
_MIN_JWT_SECRET_LEN = 32


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ── App ──────────────────────────────────────────────────
    app_env: Environment = "dev"
    app_name: str = "Assistant Studio"
    app_base_url: str = "http://localhost:3000"
    #: Who may create an account (task 6.6). `open`: anyone who can reach
    #: the server. `invite`: the first account (the owner, on a new
    #: install), and after that only someone holding an invite link for
    #: their address. Every account can use the model key, so an
    #: internet-facing server wants `invite`.
    registration: Literal["open", "invite"] = "open"
    #: One company organisation, or many (Phase 7b.8). `single`, for an
    #: internal install: the first account creates the organisation, nobody
    #: creates another, and sign-up is by invite whatever `registration`
    #: says. `multi`: anyone signed in may create one, and an uninvited
    #: sign-up gets a personal one.
    org_mode: Literal["single", "multi"] = "multi"
    #: How the proxy gets its certificate, and the address it listens on
    #: (Phase 8.2, deploy/proxy/Caddyfile). The proxy acts on them; the API
    #: reads them only for the preflight's hosting review.
    tls_mode: Literal["public", "local", "cloudflare", "acmedns"] = "public"
    bind_ip: str = ""
    #: Google sign-in (Phase 8.3): an OAuth client of the company's Google
    #: Cloud project (consent screen type Internal). Both empty: off.
    google_client_id: str = ""
    google_client_secret: str = ""
    #: The Google Workspace domain whose accounts may sign in, checked on
    #: Google's `hd` claim. Empty: any Google account, but only through an
    #: invite or a link made while signed in; auto-join needs it.
    google_allowed_domain: str = ""
    #: Where Google sends the browser back. Empty: APP_BASE_URL plus
    #: /api/v1/auth/google/callback (the proxy's one origin).
    google_redirect_uri: str = ""
    #: Google Drive knowledge (`rag/gdrive.py`): the JSON key of a Google
    #: service account, as a file (a mounted secret), or its content on one
    #: line (`jq -c . key.json`), which wins. Builders share a file or folder
    #: with its email address, as a Viewer. Both empty: off.
    google_drive_credentials_file: str = ""
    google_drive_credentials_json: str = ""
    #: The owner and admins act as admins only in a session that passed a
    #: second factor (Phase 8.4): an authenticator code, or a Google sign-in
    #: limited to GOOGLE_ALLOWED_DOMAIN. Without one they act as builders
    #: until they set one up. On in the production compose; off in
    #: development and tests.
    require_admin_2fa: bool = False
    #: Chat waits for the privacy notice to be accepted before someone's
    #: first message in a live conversation (Phase 8.7). Off only in the
    #: test suite, whose other tests chat without it; preflight warns if it
    #: is off in production.
    privacy_notice_required: bool = True
    #: Office and VPN address ranges (comma-separated CIDRs) whose per-address
    #: limits are much higher (Phase 8.4): everyone behind one office or VPN
    #: address must not share one small bucket. Per-person limits still apply.
    trusted_internal_nets: str = ""
    #: How long an invite link stays open (Phase 7b.4).
    invite_ttl_days: int = Field(default=7, ge=1, le=60)
    #: How long a password-reset link works, and an address-check link (7b.6).
    password_reset_ttl_minutes: int = Field(default=60, ge=5, le=1440)
    verify_email_ttl_hours: int = Field(default=48, ge=1, le=336)
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    log_level: str = "INFO"
    log_format: Literal["console", "json"] = "console"
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # ── Auth / crypto ────────────────────────────────────────
    jwt_secret: str = "dev-insecure-change-me"
    jwt_algorithm: str = "HS256"
    jwt_access_ttl_seconds: int = 900
    jwt_refresh_ttl_seconds: int = 2_592_000
    #: A refresh token presented again this soon after it was used, while
    #: its session has not moved on, is a retry whose reply was lost on a
    #: weak connection, not a stolen token (Phase 7a.8): a fresh pair is
    #: issued instead of revoking the session. 0 turns the grace off.
    refresh_reuse_grace_s: int = Field(default=30, ge=0, le=300)
    app_kek: str = ""

    # ── Datastores ───────────────────────────────────────────
    database_url: str = "postgresql+asyncpg://app:app@localhost:5432/app"
    #: The connection pool (task 6.5), per process. `size` connections are
    #: kept open; `max_overflow` more may be opened under load and are
    #: closed when idle. A turn holds one only while it reads or writes,
    #: not while the model is thinking, so this does not need to match
    #: AGENT_MAX_CONCURRENCY. Every API and worker process has its own
    #: pool: the total must stay under Postgres's max_connections (100).
    db_pool_size: int = Field(default=10, ge=1)
    db_max_overflow: int = Field(default=20, ge=0)
    #: How long a request waits for a free connection before failing.
    db_pool_timeout_s: float = Field(default=10.0, gt=0)
    #: Connections older than this are replaced, so one a firewall or a
    #: database restart silently dropped is not handed out for ever.
    db_pool_recycle_s: int = Field(default=1800, ge=-1)
    redis_url: str = "redis://localhost:6379/0"

    # ── Object storage ───────────────────────────────────────
    s3_endpoint: str = "http://localhost:9000"
    # Where the *browser* can reach object storage, when that differs from
    # where the API reaches it (inside Docker the API uses http://minio:9000,
    # which no browser can resolve). Empty = same as s3_endpoint.
    s3_public_endpoint: str = ""
    s3_region: str = "us-east-1"
    s3_bucket: str = "assistant-uploads"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"

    # ── Providers ────────────────────────────────────────────
    anthropic_api_key: str = ""
    voyage_api_key: str = ""
    #: Requests to one provider host (Voyage) in flight at once, per process.
    #: The worker runs ten jobs at a time: ten sources uploaded together each
    #: called Voyage at once, and on an account without a payment method
    #: (3 requests a minute) most of them ended in "error".
    provider_max_in_flight: int = Field(default=4, ge=1, le=64)
    #: Offline mode: local embedder/reranker, and no web search (plan §10).
    rag_offline: bool = False
    #: How many candidates the vector index keeps while it searches
    #: (pgvector's `hnsw.ef_search`, task 6.5). Higher finds more of the
    #: true nearest chunks and costs more time. pgvector's own default is
    #: 40, which is also the most rows a search can return: a search is
    #: always run with at least its own `top_k_dense`.
    rag_hnsw_ef_search: int = Field(default=100, ge=10, le=1000)
    #: Query embeddings kept in memory, per process (task 6.5): the same
    #: question asked again skips the embedding call. 0 switches it off.
    rag_query_cache_size: int = Field(default=512, ge=0)
    rag_query_cache_ttl_s: int = Field(default=600, ge=1)
    #: Most that contextual retrieval may spend indexing one source. Over it
    #: (by estimate, before anything is spent) the source is indexed without
    #: context lines rather than not at all (plan §5.1 step 4).
    ingest_context_budget_usd: float = 1.0
    #: How long one ingestion job may run before the worker stops it.
    ingest_job_timeout_s: int = 3600
    #: After a source is indexed, compare it with the assistant's other
    #: sources for contradicting facts (`rag.conflicts`; one Haiku call).
    conflict_check: bool = True
    #: The only folder SQLite database connections may open files from
    #: (task 6.3). A SQLite connection is a file on this server that the
    #: API opens, so without a folder to confine it to, any builder could
    #: read any database file the process can, the platform's own
    #: included. Empty: SQLite connections are refused in production, and
    #: allowed anywhere but the platform's own database elsewhere.
    db_sqlite_dir: str = ""
    #: Bearer token for `GET /metrics` (task 6.4). The page reports spend
    #: and names orgs and assistants. Empty: open outside production, and
    #: switched off in production.
    metrics_token: str = ""
    #: Longest an eval run may take (task 6.1): every case is a real turn.
    eval_job_timeout_s: int = 3600

    # ── Agent runtime ────────────────────────────────────────
    agent_max_concurrency: int = 8
    #: How long a message waits for a free turn slot before getting "busy".
    agent_queue_wait_s: float = 30.0
    #: Per-request timeout the Claude CLI uses (its API_TIMEOUT_MS).
    agent_api_timeout_ms: int = 120_000
    #: Retries of a failed model API call, made inside the CLI with backoff
    #: (its CLAUDE_CODE_MAX_RETRIES; task 5.4). Kept low for chat: a user
    #: waiting through ten retries is worse than a clear "try again".
    agent_max_retries: int = 4
    #: The CLI's stream watchdog (CLAUDE_STREAM_IDLE_TIMEOUT_MS): a response
    #: that goes silent this long is abandoned and retried.
    agent_stream_idle_timeout_ms: int = 90_000
    #: Times the platform restarts a turn whose runtime failed to start or
    #: died before saying anything (`agent/errors.PROCESS_LEVEL`).
    agent_turn_retries: int = 1
    #: The server's own networks, as CIDRs separated by commas (Phase 9.3):
    #: no internal destination may reach into them. Production pins the
    #: compose networks and lists them here.
    platform_networks: str = ""
    #: Where an approved request runs (Phase 9.1): `queue` hands it to the
    #: mail worker's queue (production: it survives an API restart, and
    #: runs once by its job id); `inline` runs it in the API process, as
    #: development and the tests do. Unset: `queue` in production.
    action_executor: Literal["queue", "inline"] | None = None
    #: When a request in a conversation ends (done, failed or declined),
    #: the assistant carries on by itself: a turn reads the outcome and
    #: finishes the task, without the person having to write again.
    request_follow_up: bool = True
    #: How old a cached database schema may get before the agent's next
    #: introspection refreshes it (plan 6.2: "auto-refresh TTL configurable").
    schema_cache_ttl_s: int = 86_400
    # auto = real SDK when ANTHROPIC_API_KEY is set (and not APP_ENV=test), else fake
    agent_driver: Literal["auto", "claude", "fake"] = "auto"
    #: How long a fake-driver turn takes (task 6.5). 0 in normal use. A
    #: load test sets it to a real turn's length, because what fills the
    #: turn slots and the pool is turns that last, not turns that are
    #: over in a millisecond.
    agent_fake_delay_ms: int = Field(default=0, ge=0)
    #: Repoints model aliases (Phase 7a.6), as JSON: {"haiku": "<pinned id>"}.
    #: Every assistant that names the alias moves at once, with no new
    #: version. The preflight refuses an unknown alias or model id.
    model_aliases: dict[str, str] = Field(default_factory=dict)
    #: Where the Claude Code CLI keeps its files (Phase 7a.5): each
    #: conversation's working directory under `scratch/`, and the CLI's own
    #: config directory (`CLAUDE_CONFIG_DIR`) under `claude/`, which holds the
    #: session transcripts it resumes from. The production image puts it on a
    #: named volume shared by the API and the worker. Keep the path short: the
    #: CLI names a transcript folder after the working directory and shortens
    #: names over 200 characters, which would hide the conversation id.
    agent_state_dir: Path = Path(tempfile.gettempdir()) / "assistant-studio"

    # ── Rate limiting (task 5.8) ─────────────────────────────
    #: Token buckets in Redis (see `security/ratelimit.py`). Each limit is
    #: "<requests>/<seconds>": that many at once, refilling over that time.
    rate_limit_enabled: bool = True
    #: How many reverse proxies in front of the API append to
    #: X-Forwarded-For. 0 (the default, and docker-compose's setup): the
    #: header is ignored, since anyone can send one, and the socket's peer is
    #: the client.
    trusted_proxy_hops: int = 0
    #: Every API request, per client IP.
    rate_limit_ip: str = "600/60"
    #: Every authenticated request, per user (API tokens included).
    rate_limit_user: str = "1200/60"
    #: Register and log in: per IP. And logging in to one account, per
    #: IP, against password guessing.
    rate_limit_auth: str = "20/60"
    #: Refreshing a session (Phase 7a.8): per session, so people behind one
    #: VPN or office address don't share a bucket, with a generous per-IP
    #: ceiling. A refresh token can't be guessed, so this is about volume.
    rate_limit_refresh: str = "10/60"
    rate_limit_refresh_ip: str = "600/60"
    rate_limit_login: str = "10/300"
    #: Signing in to one account, from anywhere (Phase 8.4): the person's
    #: own limit, so an office address isn't what runs out.
    rate_limit_login_account: str = "30/300"
    #: Sign-up and Google sign-in, per address: their own bucket, so a
    #: Monday wave of new people doesn't use up everyone's sign-ins.
    rate_limit_signup: str = "30/60"
    #: Second-factor codes, per account: six digits must not be guessable.
    rate_limit_two_factor: str = "5/300"
    #: From TRUSTED_INTERNAL_NETS, the per-address ceilings instead.
    rate_limit_auth_internal: str = "600/60"
    rate_limit_ip_internal: str = "6000/60"
    #: Sending a chat message: per user, and per org across its members.
    rate_limit_chat_user: str = "30/60"
    #: An Employee's own (Phase 8.9): lower, since a script or a loop in
    #: Chat would otherwise run up the organisation's spend.
    rate_limit_chat_employee: str = "10/60"
    rate_limit_chat_org: str = "300/60"
    #: The AI helpers (writing a prompt, recommending a pipeline), per user.
    rate_limit_assist: str = "10/60"
    #: Work that reaches other systems or starts jobs (uploads, reindexing,
    #: connection tests, MCP checks), per user.
    rate_limit_heavy: str = "30/60"
    #: Test emails an admin sends themselves (Phase 7b.5).
    rate_limit_mail_test: str = "3/3600"
    #: Reset and address-check emails, per address and per IP (Phase 7b.6).
    rate_limit_account_mail: str = "5/3600"
    rate_limit_account_mail_ip: str = "20/3600"

    # ── MCP servers (Phase 4) ────────────────────────────────
    #: Accept plain-http MCP URLs. Off by default: headers usually carry a
    #: credential. For a local test server only.
    mcp_allow_insecure_urls: bool = False
    #: The MCP runner (task 4.4): stdio servers run there, not in the API.
    mcp_runner_url: str = "http://127.0.0.1:8100"
    #: Shared with the runner only. Required in production; in development,
    #: derived from this deployment's own secrets when unset (see below).
    mcp_runner_token: str = ""
    #: How long one MCP tool call may take before the model is told it failed.
    mcp_call_timeout_s: float = 120.0

    # ── Email (Phase 7b.5) ───────────────────────────────────
    # Environment only, never editable in the app: whoever could change the
    # server could point it at their own and collect the password.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    #: `starttls` (port 587, Gmail's), `ssl` (port 465) or `none` (a relay on
    #: the same network only).
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    mail_from: str = ""
    mail_from_name: str = "Assistant Studio"
    #: `smtp` sends; `console` logs each message (development); `memory`
    #: keeps them in the process (tests); `off` sends nothing. Unset: `smtp`
    #: when SMTP_HOST is set, otherwise `console` in development and `off`
    #: in production.
    mail_backend: Literal["smtp", "console", "memory", "off"] | None = None
    #: Attempts per message before it is recorded as failed.
    mail_max_tries: int = Field(default=5, ge=1, le=20)

    # ── Observability ────────────────────────────────────────
    otel_exporter_otlp_endpoint: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = ""
    #: What tracing (Langfuse, any OpenTelemetry collector) receives (Phase
    #: 8.10): "metadata" (ids, model, tokens, cost, tool names, timings) or
    #: "full" (messages, answers, tool input and output too). Empty: metadata
    #: in production, full elsewhere. Full content is a second copy that
    #: erasure and retention don't reach.
    trace_content: Literal["", "metadata", "full"] = ""

    # ── Seed ─────────────────────────────────────────────────
    seed_admin_email: str = "admin@example.com"
    seed_admin_password: str = "admin12345"
    seed_org_name: str = "Demo Org"

    # ── Derived / helpers ────────────────────────────────────
    @property
    def trace_full(self) -> bool:
        """Whether traces carry content (Phase 8.10)."""
        if self.trace_content:
            return self.trace_content == "full"
        return not self.is_production

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def executor_mode(self) -> Literal["queue", "inline"]:
        """Where approved requests run (Phase 9.1), with the unset case decided."""
        if self.action_executor is not None:
            return self.action_executor
        return "queue" if self.is_production else "inline"

    @property
    def mail_transport(self) -> Literal["smtp", "console", "memory", "off"]:
        """Where mail goes (Phase 7b.5), with the unset case decided."""
        if self.mail_backend is not None:
            return self.mail_backend
        if self.smtp_host:
            return "smtp"
        return "off" if self.is_production else "console"

    @property
    def mcp_runner_token_effective(self) -> str:
        """The runner token to use. Outside production an unset one is derived
        from APP_KEK (or JWT_SECRET), so a local runner started with
        `scripts/dev-mcp-runner.ps1` agrees with the API without anyone
        editing `.env`. The runner never sees the key it came from."""
        if self.mcp_runner_token or self.is_production:
            return self.mcp_runner_token
        seed = (self.app_kek or self.jwt_secret).encode()
        return hmac.new(seed, b"assistant-studio/mcp-runner-token", hashlib.sha256).hexdigest()

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def sync_database_url(self) -> str:
        """Alembic (and other sync consumers) need a non-async driver URL."""
        return self.database_url.replace("+asyncpg", "").replace("+aiosqlite", "")

    @field_validator("database_url")
    @classmethod
    def _check_async_driver(cls, v: str, info: ValidationInfo) -> str:
        if v.startswith("postgresql") and "+asyncpg" not in v:
            raise ValueError("DATABASE_URL must use the postgresql+asyncpg driver")
        if v.startswith("sqlite") and "+aiosqlite" not in v:
            raise ValueError("sqlite DATABASE_URL must use the sqlite+aiosqlite driver")
        return v

    @field_validator("app_kek")
    @classmethod
    def _check_kek_shape(cls, v: str) -> str:
        if not v:
            return v
        try:
            raw = base64.b64decode(v, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("APP_KEK must be base64") from exc
        if len(raw) != _KEK_BYTES:
            raise ValueError("APP_KEK must decode to exactly 32 bytes")
        return v

    @model_validator(mode="after")
    def validate_production_secrets(self) -> Settings:
        if not self.is_production:
            if self.jwt_secret in _PLACEHOLDER_SECRETS:
                # Keep dev unblocked but make it obvious this is ephemeral.
                object.__setattr__(self, "jwt_secret", secrets.token_urlsafe(48))
                warnings.warn(
                    "JWT_SECRET is a placeholder; generated an ephemeral one for this "
                    "process. Tokens will not survive a restart.",
                    stacklevel=2,
                )
            return self

        problems: list[str] = []
        if self.jwt_secret in _PLACEHOLDER_SECRETS or len(self.jwt_secret) < _MIN_JWT_SECRET_LEN:
            problems.append("JWT_SECRET must be set to a strong value (>= 32 chars)")
        if not self.app_kek:
            problems.append("APP_KEK must be set (base64 of 32 random bytes)")
        if not self.anthropic_api_key:
            problems.append("ANTHROPIC_API_KEY must be set")
        if self.mcp_allow_insecure_urls:
            # It also lifts the private-address check (it is for a test
            # server on localhost), which in production is an open door to
            # the metadata service and every internal port.
            problems.append("MCP_ALLOW_INSECURE_URLS is for local development only")
        if self.mcp_runner_url and not self.mcp_runner_token:
            problems.append("MCP_RUNNER_TOKEN must be set when MCP_RUNNER_URL is")
        if self.s3_secret_key in _DEFAULT_S3_SECRETS:
            problems.append("S3_SECRET_KEY must be changed from its default")
        if self.log_format != "json":
            warnings.warn("LOG_FORMAT should be 'json' in production", stacklevel=2)
        if problems:
            raise RuntimeError("Refusing to start in production:\n  - " + "\n  - ".join(problems))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

__all__ = ["Settings", "get_settings", "settings"]
