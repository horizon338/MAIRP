# Windows equivalent of `make` targets: scripts\dev.ps1 -Task dev|test|lint|migrate|bootstrap|db|wait|down
param(
    [ValidateSet("dev", "db", "wait", "migrate", "bootstrap", "test", "lint", "down")]
    [string]$Task = "dev"
)

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

function Invoke-Step([string]$Name, [scriptblock]$Action) {
    Write-Host "==> $Name" -ForegroundColor Cyan
    & $Action
    if ($LASTEXITCODE -ne 0) { throw "step failed: $Name (exit $LASTEXITCODE)" }
}

function Wait-Db {
    Write-Host "==> wait for postgres" -ForegroundColor Cyan
    for ($i = 0; $i -lt 60; $i++) {
        docker compose exec -T db pg_isready -U mairp -d mairp 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { return }
        Start-Sleep -Seconds 1
    }
    throw "postgres not ready within 60s"
}

function Invoke-Migrate {
    Invoke-Step "alembic upgrade head" { uv run alembic upgrade head }
}

function Invoke-Bootstrap {
    Invoke-Step "bootstrap app role" { uv run python -m src.db.bootstrap }
}

switch ($Task) {
    "db"        { Invoke-Step "docker compose up -d db" { docker compose up -d db } }
    "wait"      { Wait-Db }
    "migrate"   { Invoke-Migrate }
    "bootstrap" { Invoke-Bootstrap }
    "test"      {
        Invoke-Migrate
        Invoke-Bootstrap
        Invoke-Step "alembic check (model/migration drift)" { uv run alembic check }
        Invoke-Step "pytest" { uv run pytest -q }
    }
    "lint"      {
        Invoke-Step "ruff check" { uv run ruff check . }
        Invoke-Step "ruff format --check" { uv run ruff format --check . }
    }
    "down"      { Invoke-Step "docker compose down" { docker compose down } }
    "dev"       {
        Invoke-Step "docker compose up -d db" { docker compose up -d db }
        Wait-Db
        Invoke-Migrate
        Invoke-Bootstrap
        Invoke-Step "uvicorn" { uv run uvicorn src.api.main:app --reload --port 8000 }
    }
}
