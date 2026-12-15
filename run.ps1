# Windows: 백엔드(8765)와 프론트엔드(3000)를 함께 실행. 창을 닫거나 Ctrl+C로 종료.
# 필요: uv (https://docs.astral.sh/uv/), Node.js 또는 bun
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"  # claude 기본 설치 위치

$busy = $false
foreach ($port in 8765, 3000) {
    $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($conn) {
        $proc = Get-Process -Id $conn.OwningProcess -ErrorAction SilentlyContinue
        Write-Host "포트 $port 사용 중 (PID $($conn.OwningProcess): $($proc.ProcessName))" -ForegroundColor Yellow
        $busy = $true
    }
}
if ($busy) { Write-Host "이미 JARVIS가 실행 중일 수 있습니다. 종료하려면: Stop-Process -Id <PID>"; exit 1 }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "uv가 없어 설치합니다..."
    powershell -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

# claude 설치·로그인 + Google/Spotify 연결 점검 (필요하면 로그인 창을 띄움)
Push-Location backend
uv run python -m jarvis.setup
if ($LASTEXITCODE -ne 0) { Pop-Location; exit 1 }
Pop-Location

$front = if (Get-Command bun -ErrorAction SilentlyContinue) { "bun" } else { "npm" }
if (-not (Test-Path frontend\node_modules)) { Push-Location frontend; & $front install; Pop-Location }

$backend = Start-Process -PassThru -NoNewWindow -WorkingDirectory backend `
    -FilePath uv -ArgumentList "run", "uvicorn", "jarvis.server:app", "--host", "127.0.0.1", "--port", "8765"
$frontend = Start-Process -PassThru -NoNewWindow -WorkingDirectory frontend `
    -FilePath "cmd.exe" -ArgumentList "/c", "$front run dev"

Write-Host "JARVIS 실행 중: http://localhost:3000  (종료: Ctrl+C)" -ForegroundColor Cyan
try {
    Wait-Process -Id $backend.Id
} finally {
    foreach ($p in $backend, $frontend) {
        if ($p -and -not $p.HasExited) { taskkill /PID $p.Id /T /F | Out-Null }
    }
}
