# Lint + typecheck + test everything CI runs. Run from anywhere:  .\scripts\check.ps1
. (Join-Path $PSScriptRoot "_lib.ps1")
$root = Get-RepoRoot
$py = Get-VenvPython
Set-Location $root

Write-Host "==> ruff" -ForegroundColor Cyan
Invoke-Native $py "-m" "ruff" "check" "apps/api"
Invoke-Native $py "-m" "ruff" "format" "--check" "apps/api"

Write-Host "==> mypy (this platform, then Linux as CI and the containers run it)" -ForegroundColor Cyan
Push-Location (Join-Path $root "apps\api")
try {
    Invoke-Native $py "-m" "mypy" "app" "scripts"
    # Windows-only and POSIX-only code both exist (the MCP jail, the event
    # loop check); a Windows-only run never type-checks the Linux branch.
    Invoke-Native $py "-m" "mypy" "app" "scripts" "--platform" "linux"
}
finally { Pop-Location }

Write-Host "==> pytest" -ForegroundColor Cyan
# One worker per CPU (pytest-xdist): each has its own temp folder and SQLite
# database, so the unit tests don't share anything. It took 1h40m in one.
Invoke-Native $py "-m" "pytest" "apps/api" "-q" "-m" "not integration" "-n" "auto"

Write-Host "==> pytest (integration: needs Docker Postgres and Redis up)" -ForegroundColor Cyan
# A test that can't reach Postgres or Redis fails instead of skipping, so a
# stopped container can't pass for a green run (Phase 7b.9). MySQL, Mongo
# and the local models stay optional here: set REQUIRE_INTEGRATION=all when
# the `datastores` profile is up and the models are downloaded.
if (-not $env:REQUIRE_INTEGRATION) { $env:REQUIRE_INTEGRATION = "postgres,redis" }
# Not in parallel: these share the dev Postgres, Redis and MinIO.
Invoke-Native $py "-m" "pytest" "apps/api" "-q" "-m" "integration"

# Both test processes have exited, so nothing holds their files open any
# more: remove their folders under %TEMP%\assistant-studio-tests (on Windows
# a run can't delete its own SQLite file at exit; see tests/temp_dirs.py).
Push-Location (Join-Path $root "apps\api")
try { Invoke-Native $py "-m" "tests.temp_dirs" }
finally { Pop-Location }

Write-Host "==> alembic check (models vs. migrated Postgres schema)" -ForegroundColor Cyan
# The unit tier runs the same check on SQLite; this is the Postgres side, the
# only place the pgvector HNSW / GIN indexes exist. Assumes the dev database
# is at head (`python -m alembic upgrade head` from apps/api if not).
Push-Location (Join-Path $root "apps\api")
try { Invoke-Native $py "-m" "alembic" "check" }
finally { Pop-Location }

Write-Host "==> shared types (generated from the OpenAPI schema)" -ForegroundColor Cyan
# The pytest snapshot above keeps openapi.json in step with the API; this keeps
# the generated TypeScript in step with openapi.json, then compiles it.
Invoke-Native "npm" "run" "gen:check" "-w" "@assistant-studio/shared"
Invoke-Native "npm" "run" "typecheck" "-w" "@assistant-studio/shared"

Write-Host "==> web typecheck + lint + unit tests" -ForegroundColor Cyan
Invoke-Native "npm" "run" "typecheck" "-w" "web"
Invoke-Native "npm" "run" "lint" "-w" "web"
Invoke-Native "npm" "run" "test" "-w" "web"

Write-Host "==> prettier --check" -ForegroundColor Cyan
Invoke-Native "npm" "run" "format:check"

# Phase 8.11: the employee flows in a browser. Playwright starts its own
# API on 8020 (SQLite, the fake driver) and web app on 3020; ports 8020 and
# 3020 must be free. Uses the Chromium already in %LOCALAPPDATA%\ms-playwright.
Write-Host "==> browser tests (Playwright)" -ForegroundColor Cyan
Invoke-Native "npm" "run" "e2e" "-w" "web"

Write-Host "`nAll green." -ForegroundColor Green
