from __future__ import annotations

import asyncio
import atexit
import base64
import os
import shutil
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from tests.temp_dirs import new_run_dir, release, sweep

# Everything a test run writes to "temp" goes into one folder,
# %TEMP%/assistant-studio-tests/run-XXXX, removed when the run ends; finished
# runs' leftovers are swept first (see tests/temp_dirs.py). They used to
# scatter across the system temp directory and were never removed: hundreds
# of folders. KEEP_TEST_FILES=1 keeps a run's folder.
# Must happen before anything under app.* imports app.config.
sweep()
_TMP = new_run_dir()
for _var in ("TMP", "TEMP", "TMPDIR"):
    os.environ[_var] = str(_TMP)
tempfile.tempdir = str(_TMP)
if not os.environ.get("KEEP_TEST_FILES"):
    atexit.register(shutil.rmtree, _TMP, ignore_errors=True)
# Registered after, so it runs first (atexit is last in, first out): the lock
# has to be let go before the folder can be removed.
atexit.register(release)
os.environ.setdefault("APP_ENV", "test")
# Under `pytest -n`, each worker is a process of its own, and every test drops
# and recreates the tables: a database file named in DATABASE_URL (CI's
# ./ci.db) gets one copy per worker instead of being shared.
_worker = os.environ.get("PYTEST_XDIST_WORKER")
_named = os.environ.get("DATABASE_URL", "")
if _worker and _named.startswith("sqlite") and _named.endswith(".db"):
    os.environ["DATABASE_URL"] = f"{_named[: -len('.db')]}-{_worker}.db"
os.environ.setdefault("DATABASE_URL", f"sqlite+aiosqlite:///{_TMP / 'test.db'}")
os.environ.setdefault("JWT_SECRET", "test-secret-value-that-is-long-enough-xxxxxxxx")
# A key of the suite's own, so it needs no .env and never uses the real one.
os.environ.setdefault("APP_KEK", base64.b64encode(b"tests-only".ljust(32, b".")).decode())
os.environ.setdefault("LOG_FORMAT", "console")
# The suite makes hundreds of requests from one address in seconds; rate
# limits are off unless a test turns them on (test_rate_limit.py).
os.environ.setdefault("RATE_LIMIT_ENABLED", "0")
# Tests that need an MCP runner start their own; nothing else should reach one.
os.environ.setdefault("MCP_RUNNER_URL", "")
# Mail stays in the process (Phase 7b.5), whatever the repo .env says: a test
# must never email anyone. Assigned, not defaulted, for that reason.
os.environ["MAIL_BACKEND"] = "memory"
# Phase 8.7: the notice's own tests turn it on; the rest chat without it.
os.environ["PRIVACY_NOTICE_REQUIRED"] = "0"
# A request that ends starts a turn of its own; the follow-up tests turn
# it on, the rest decide requests without one starting under them.
os.environ["REQUEST_FOLLOW_UP"] = "0"


import pytest  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.session import get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402


def _sqlite_without_syncing(dbapi_connection: Any, _record: Any) -> None:
    """A test database lives for one test, so nothing it writes needs to
    survive a crash. Every test drops and recreates the tables, and with each
    write synced to disk the suite waited on the disk, not the CPU: 16
    parallel workers kept it 200% busy at 26% CPU."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA synchronous=OFF")
    cursor.execute("PRAGMA journal_mode=MEMORY")
    cursor.execute("PRAGMA temp_store=MEMORY")
    cursor.close()


if get_engine().url.get_backend_name() == "sqlite":
    event.listen(get_engine().sync_engine, "connect", _sqlite_without_syncing)


@pytest.fixture(autouse=True)
async def _fresh_schema() -> AsyncIterator[None]:
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest.fixture(autouse=True)
async def _turns_end_with_their_test(_fresh_schema: None) -> AsyncIterator[None]:
    """A turn runs as a task of its own (QOS-01) and can outlive the request
    that started it by a moment (its last writes). Each test waits for its
    turns, and stops any still running, before its tables are dropped:
    otherwise a turn from one test failed noisily inside the next."""
    yield
    from app.services import turns

    if turns._tasks:
        await asyncio.wait(list(turns._tasks), timeout=10)
    if turns._tasks:
        await turns.shutdown(wait_s=5)


@pytest.fixture(autouse=True)
def _fresh_queue() -> Iterator[None]:
    """The job queue keeps one Redis pool for the process, and a pool belongs
    to the event loop that made it. Each test has its own loop, so a pool
    left by an earlier test is dead: the next enqueue failed, and a new data
    source came back as "error" instead of "pending", but only in the test
    that happened to run second. Start each test without one."""
    from app import queue

    queue._state.pool = None
    yield
    queue._state.pool = None


@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    """A raw session for tests that hit models directly, bypassing the API."""
    async with get_sessionmaker()() as session:
        yield session


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
async def registered(client: AsyncClient) -> dict[str, str]:
    """Register a user and return its token pair + email."""
    email = "user@example.com"
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "supersecret", "name": "Test User"},
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return {"email": email, **data}


@pytest.fixture
def auth_headers(registered: dict[str, str]) -> dict[str, str]:
    return {"Authorization": f"Bearer {registered['access_token']}"}


@pytest.fixture
async def org_headers(client: AsyncClient, registered: dict[str, str]) -> dict[str, str]:
    """Auth headers + the X-Org-Id of the user's personal org."""
    h = {"Authorization": f"Bearer {registered['access_token']}"}
    me = await client.get("/api/v1/auth/me", headers=h)
    org_id = me.json()["memberships"][0]["org_id"]
    return {**h, "X-Org-Id": org_id}


# ── MCP (Phase 4) ────────────────────────────────────────────

import socket  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from collections.abc import Iterator  # noqa: E402

import httpx  # noqa: E402

API_DIR = Path(__file__).resolve().parents[1]
ECHO_SERVER = API_DIR / "tests" / "fixtures" / "mcp_echo_server.py"
RUNNER_TOKEN = "runner-test-token-0123456789"
#: Put in the runner's own environment; a server must never see it.
CANARY = "kek-canary-must-not-reach-the-server"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _serve(args: list[str], url: str, env: dict[str, str] | None = None) -> subprocess.Popen[bytes]:
    proc = subprocess.Popen(
        args,
        cwd=API_DIR,
        env=env or dict(os.environ),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(150):
        try:
            httpx.get(url, timeout=1)
            return proc
        except httpx.HTTPError:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError(f"{args} did not start")


@pytest.fixture(scope="module")
def runner() -> Iterator[str]:
    """A real MCP runner (task 4.4), with a canary secret in its environment."""
    port = free_port()
    env = {
        **os.environ,
        "MCP_RUNNER_TOKEN": RUNNER_TOKEN,
        "MCP_RUNNER_PORT": str(port),
        "APP_KEK": CANARY,
        "JWT_SECRET": CANARY,
    }
    base = f"http://127.0.0.1:{port}"
    proc = _serve([sys.executable, "-m", "app.mcp.runner"], f"{base}/healthz", env)
    try:
        yield base
    finally:
        proc.terminate()
        proc.wait(10)


@pytest.fixture(scope="module")
def echo_http() -> Iterator[str]:
    """The echo MCP server over streamable HTTP; yields its endpoint URL."""
    port = free_port()
    proc = _serve(
        [sys.executable, str(ECHO_SERVER), "http", str(port)], f"http://127.0.0.1:{port}/mcp"
    )
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        proc.terminate()
        proc.wait(10)
