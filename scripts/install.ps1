# glance installer for Windows. Run it through install.cmd (double-click, or
# `.\install.cmd` from a terminal) - Windows refuses to run .ps1 files directly
# under its default execution policy.
#
#   install.cmd              install, pick a model for this PC, download it
#   install.cmd -NoModel     skip the model download (do it later)
#   install.cmd -Startup     also start glance when you sign in
#
# Safe to re-run: every step checks before it acts, and an interrupted model
# download resumes where it stopped.

param(
    [switch]$NoModel,
    [switch]$Startup,
    [switch]$Yes
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Say($msg)  { Write-Host "==> $msg" -ForegroundColor Cyan }
function Warn($msg) { Write-Host "warning: $msg" -ForegroundColor Yellow }

function Confirm-Step($question) {
    if ($Yes) { return $true }
    $a = Read-Host "$question [Y/n]"
    return ($a -eq '' -or $a -match '^[Yy]')
}

function Update-SessionPath {
    # winget installs land on PATH for *new* shells only; pull them into this one.
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $extra = @("$env:USERPROFILE\.local\bin", "$env:LOCALAPPDATA\Microsoft\WinGet\Links",
               "$env:LOCALAPPDATA\Programs\Ollama")
    $env:Path = (@($machine, $user) + $extra) -join ';'
}

function Invoke-WithRetry([scriptblock]$Block, [int]$Tries = 5) {
    # Slow or flaky connections drop large downloads; uv and ollama both
    # resume, so simply running the step again is the fix.
    for ($i = 1; $i -le $Tries; $i++) {
        & $Block
        if ($LASTEXITCODE -eq 0) { return $true }
        Warn "attempt $i of $Tries failed (exit $LASTEXITCODE); retrying"
        Start-Sleep -Seconds 5
    }
    return $false
}

Update-SessionPath

# --- 1. uv ------------------------------------------------------------------
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Say "uv (Python package manager) is not installed"
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "winget is missing. Install uv from https://docs.astral.sh/uv/ and re-run."
    }
    winget install --id astral-sh.uv -e --accept-source-agreements --accept-package-agreements
    Update-SessionPath
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw "uv did not install. Re-run install.cmd, or install it from https://docs.astral.sh/uv/"
    }
}
Say "uv $(uv --version)"

# --- 2. Python + dependencies ------------------------------------------------
# uv downloads its own Python 3.13, so nothing from python.org or the Store is
# needed. The hud extra is the floating panel (PyQt6).
$env:UV_HTTP_TIMEOUT = '180'
$env:UV_HTTP_RETRIES = '10'
Say "installing Python and dependencies (first run downloads ~150 MB)"
if (-not (Invoke-WithRetry { uv sync --python 3.13 --extra hud })) {
    throw "dependency install failed; check your connection and re-run install.cmd"
}
$Py = Join-Path $Root '.venv\Scripts\python.exe'

# --- 3. Ollama (runs the model) ----------------------------------------------
$haveOllama = [bool](Get-Command ollama -ErrorAction SilentlyContinue)
if (-not $haveOllama) {
    Say "Ollama (runs the vision model locally) is not installed"
    if (Confirm-Step "Install Ollama with winget now? (~2 GB download)") {
        winget install --id Ollama.Ollama -e --accept-source-agreements --accept-package-agreements
        Update-SessionPath
        $haveOllama = [bool](Get-Command ollama -ErrorAction SilentlyContinue)
    }
    if (-not $haveOllama) {
        Warn "no Ollama. Install it from https://ollama.com/download, then run: install.cmd"
    }
}
if ($haveOllama) {
    # The installer starts the tray app; make sure the server is up either way.
    try {
        Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 http://127.0.0.1:11434/api/tags | Out-Null
    } catch {
        Say "starting the Ollama server"
        Start-Process -WindowStyle Hidden ollama -ArgumentList 'serve'
        Start-Sleep -Seconds 4
    }
}

# --- 4. Model sized for this PC ----------------------------------------------
Say "choosing a vision model for this PC"
& $Py scripts\pick_model.py --apply
if ($haveOllama -and -not $NoModel) {
    $model = (& $Py -c "from glance.config import load_config; print(load_config('config.yaml').provider.model)").Trim()
    Say "downloading $model (resumes if the connection drops)"
    if (-not (Invoke-WithRetry { ollama pull $model } 20)) {
        Warn "model download did not finish. Re-run install.cmd to resume it."
    }
}

# --- 5. Optional: start at sign-in -------------------------------------------
if ($Startup) {
    $lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'glance.lnk'
    $sh = New-Object -ComObject WScript.Shell
    $s = $sh.CreateShortcut($lnk)
    # pythonw: no console window; the tray icon is the way back in.
    $s.TargetPath = Join-Path $Root '.venv\Scripts\pythonw.exe'
    $s.Arguments = 'main.py --hud --processor openai'
    $s.WorkingDirectory = $Root
    $s.Description = 'glance'
    $s.Save()
    Say "glance will start when you sign in ($lnk). Delete that shortcut to undo."
}

# --- 6. Report ---------------------------------------------------------------
Say "readiness check"
& $Py scripts\doctor.py
Write-Host ""
Write-Host "Start glance:   .\glance.cmd" -ForegroundColor Green
Write-Host "Hotkeys:        Ctrl+Alt+1 summarize   Ctrl+Alt+2 solve   Ctrl+Alt+3 explain code"
Write-Host "                Ctrl+Alt+4 dashboard   Ctrl+Alt+0 pause   Ctrl+Alt+. show/hide panel"
