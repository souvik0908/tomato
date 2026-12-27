<#
Starts the whole Tomato application locally, then the live demo.

1. Postgres and Redis (docker compose), waiting until they're healthy
2. Database migrations (alembic upgrade head)
3. The API on -Port (8010) with the dispatch worker inside it
4. The live demo (scripts/demo.py): registers users, plays a busy run and opens
   a page with one panel per user on -DemoPort (8020)

Ctrl+C stops the demo and the API. Postgres and Redis keep running
(docker compose stop to stop them).

Usage:
    .\start.ps1
    .\start.ps1 -Orders 40 -Riders 15
    .\start.ps1 -NoDemo          # just the API
If scripts are blocked: powershell -ExecutionPolicy Bypass -File .\start.ps1
#>
param(
    [int]$Port = 8010,
    [int]$DemoPort = 8020,
    [int]$Orders = 20,
    [int]$Riders = 10,
    [switch]$NoDemo
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }

foreach ($p in $Port, $DemoPort) {
    if (Get-NetTCPConnection -State Listen -LocalPort $p -ErrorAction SilentlyContinue) {
        throw "Port $p is already in use. Pick another with -Port / -DemoPort."
    }
}
if (-not (Test-Path .env)) { throw "No .env file. Copy .env.example to .env and fill it in." }

Step "Starting Postgres and Redis"
docker compose up -d --wait
if ($LASTEXITCODE) { throw "docker compose failed. Is Docker Desktop running?" }

Step "Applying database migrations"
uv run alembic upgrade head
if ($LASTEXITCODE) { throw "Migrations failed." }

# These apply to the API started below only; the user's shell is restored at the end.
$saved = @{}
$overrides = @{
    RUN_WORKER_IN_API = "true"
    # The demo registers and logs in a few dozen users from one IP at once.
    RATE_LIMIT_AUTH_PER_MINUTE = "1000"
    # Show the demo's console output as it happens.
    PYTHONUNBUFFERED = "1"
}
foreach ($name in $overrides.Keys) {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
    [Environment]::SetEnvironmentVariable($name, $overrides[$name], "Process")
}

$api = $null
try {
    Step "Starting the API on http://localhost:$Port (docs: /docs)"
    $apiArgs = @("-m", "uvicorn", "app.main:app", "--port", $Port)
    # During the demo, one log line per request would bury the demo's own output.
    if (-not $NoDemo) { $apiArgs += "--no-access-log" }
    $api = Start-Process -FilePath ".venv\Scripts\python.exe" -NoNewWindow -PassThru `
        -ArgumentList $apiArgs

    $healthy = $false
    for ($i = 0; $i -lt 60 -and -not $api.HasExited; $i++) {
        Start-Sleep -Milliseconds 500
        try { Invoke-RestMethod "http://localhost:$Port/health" | Out-Null; $healthy = $true; break } catch {}
    }
    if (-not $healthy) { throw "The API didn't become healthy. See its output above." }
    Write-Host "API is up." -ForegroundColor Green

    if ($NoDemo) {
        Write-Host "Press Ctrl+C to stop."
        Wait-Process -Id $api.Id
    } else {
        Step "Starting the live demo on http://localhost:$DemoPort"
        uv run python -m scripts.demo --base-url "http://localhost:$Port" --port $DemoPort `
            --orders $Orders --riders $Riders
    }
}
finally {
    if ($api -and -not $api.HasExited) {
        Step "Stopping the API"
        # /T: .venv\Scripts\python.exe is a launcher; the real server is its child process.
        taskkill /PID $api.Id /T /F | Out-Null
    }
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name], "Process") }
}
