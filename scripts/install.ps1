# glance installer for Windows 10 (2004+) and 11.
#
# From the web - nothing else needed:
#   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Kambot12/glance/main/scripts/install.ps1 | iex"
#
# From a download or clone: double-click install.cmd, or
#   .\install.cmd [-Model 2b|4b|8b|30b] [-Cpu] [-NoStartup] [-Yes]
#   .\install.cmd -Uninstall
#
# It installs Python (through uv) and glance's dependencies, downloads the
# vision model you pick plus llama.cpp to run it, locks the model server to
# this PC with an API key, links glance to it, adds glance to the Start menu
# and to sign-in, and starts it. Safe to re-run: every step checks first, and
# an interrupted download resumes where it stopped.

param(
    [string]$Model = '',
    [switch]$Cpu,
    [switch]$NoStartup,
    [switch]$Yes,
    [switch]$Uninstall,
    [string]$Dir = ''
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # PowerShell 5.1's progress bar makes downloads crawl
$Repo = 'Kambot12/glance'
$Branch = if ($env:GLANCE_BRANCH) { $env:GLANCE_BRANCH } else { 'main' }

function Say($msg)  { Write-Host "==> $msg" -ForegroundColor Cyan }
function Warn($msg) { Write-Host "warning: $msg" -ForegroundColor Yellow }

function Invoke-Retry([scriptblock]$Block, [int]$Tries = 6) {
    for ($i = 1; $i -le $Tries; $i++) {
        # Reset first: a cmdlet leaves $LASTEXITCODE alone, so a stale value
        # from an earlier native command would fail a successful download.
        $global:LASTEXITCODE = 0
        try { & $Block; if ($LASTEXITCODE -eq 0) { return $true } } catch { Warn $_ }
        if ($i -lt $Tries) { Warn "attempt $i of $Tries failed; retrying"; Start-Sleep -Seconds (3 * $i) }
    }
    return $false
}

# --- 0. Get the code, when run straight from the web -------------------------
$here = if ($PSScriptRoot) { Split-Path -Parent $PSScriptRoot } else { $null }
if (-not $here -or -not (Test-Path (Join-Path $here 'main.py'))) {
    $dest = if ($Dir) { $Dir } else { Join-Path $env:LOCALAPPDATA 'Programs\glance' }
    Say "downloading glance ($Branch) to $dest"
    $tmp = Join-Path $env:TEMP "glance-$([guid]::NewGuid().ToString('N'))"
    New-Item -ItemType Directory -Force $tmp | Out-Null
    $zip = Join-Path $tmp 'glance.zip'
    $url = "https://github.com/$Repo/archive/refs/heads/$Branch.zip"
    if (-not (Invoke-Retry { Invoke-WebRequest -UseBasicParsing $url -OutFile $zip })) {
        throw "could not download $url"
    }
    Expand-Archive $zip -DestinationPath $tmp -Force
    $src = Get-ChildItem $tmp -Directory | Select-Object -First 1
    New-Item -ItemType Directory -Force $dest | Out-Null
    # Copy over an existing install: config.yaml, .env and .venv are not in
    # the archive, so an update keeps them.
    Copy-Item -Path (Join-Path $src.FullName '*') -Destination $dest -Recurse -Force
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    $next = @{}
    foreach ($k in $PSBoundParameters.Keys) { $next[$k] = $PSBoundParameters[$k] }
    & (Join-Path $dest 'scripts\install.ps1') @next
    return
}
$Root = $here
Set-Location $Root
$Py = Join-Path $Root '.venv\Scripts\python.exe'
$Pyw = Join-Path $Root '.venv\Scripts\pythonw.exe'
$Shortcuts = @(
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'glance.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'glance.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Startup')) 'glance.lnk')
)

# --- Uninstall ----------------------------------------------------------------
if ($Uninstall) {
    Say "stopping glance and its model server"
    Get-CimInstance Win32_Process -Filter "Name='python.exe' or Name='pythonw.exe'" |
        Where-Object { $_.CommandLine -like "*$Root*main.py*" -or $_.CommandLine -like '*main.py*--hud*' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    if (Test-Path $Py) { & $Py scripts\model.py stop }
    foreach ($s in $Shortcuts) { if (Test-Path $s) { Remove-Item $s; Say "removed $s" } }
    $data = Join-Path $env:LOCALAPPDATA 'glance'
    $answer = if ($Yes) { 'y' } else { Read-Host "Also delete downloaded models and llama.cpp in $data? [y/N]" }
    if ($answer -match '^[Yy]') { Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue; Say "removed $data" }
    Write-Host "glance itself is in $Root - delete that folder to finish." -ForegroundColor Green
    return
}

function Update-SessionPath {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = (@($machine, $user, "$env:USERPROFILE\.local\bin",
                   "$env:LOCALAPPDATA\Microsoft\WinGet\Links") -join ';')
}

function Install-UvDirect {
    # winget is missing on some machines and fails on flaky connections; uv's
    # own release zip, checked against its published SHA-256, works anywhere.
    $rel = Invoke-RestMethod -UseBasicParsing 'https://api.github.com/repos/astral-sh/uv/releases/latest'
    $asset = $rel.assets | Where-Object { $_.name -eq 'uv-x86_64-pc-windows-msvc.zip' }
    $sumUrl = ($rel.assets | Where-Object { $_.name -eq 'uv-x86_64-pc-windows-msvc.zip.sha256' }).browser_download_url
    $tmp = Join-Path $env:TEMP 'uv-install.zip'
    if (-not (Invoke-Retry { Invoke-WebRequest -UseBasicParsing $asset.browser_download_url -OutFile $tmp })) { throw 'could not download uv' }
    $want = ((Invoke-WebRequest -UseBasicParsing $sumUrl).Content -split '\s+')[0]
    if ((Get-FileHash $tmp -Algorithm SHA256).Hash -ne $want.ToUpper()) { throw 'uv download failed its checksum' }
    $bin = "$env:USERPROFILE\.local\bin"
    New-Item -ItemType Directory -Force $bin | Out-Null
    Expand-Archive $tmp -DestinationPath $bin -Force
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    if ($user -notlike "*$bin*") { [Environment]::SetEnvironmentVariable('Path', "$bin;$user", 'User') }
}

Update-SessionPath

# --- 1. uv (which brings its own Python) ---------------------------------------
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Say "installing uv (Python package manager)"
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install --id astral-sh.uv -e --silent --accept-source-agreements --accept-package-agreements | Out-Null
        Update-SessionPath
    }
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { Install-UvDirect; Update-SessionPath }
}
Say "$(uv --version)"

# --- 2. Python + dependencies --------------------------------------------------
$env:UV_HTTP_TIMEOUT = '180'
$env:UV_HTTP_RETRIES = '10'
Say "installing Python and glance's dependencies"
if (-not (Invoke-Retry { uv sync --python 3.13 --extra hud })) {
    throw "dependency install failed; check the connection and run the installer again"
}

# --- 3. The model ---------------------------------------------------------------
# Check the machine (CPU, RAM, graphics), recommend a size, show them all,
# and let the user choose - Enter takes the recommendation.
$fit = (& $Py -c "from glance.hardware import TIERS, detect, recommend; r = recommend(detect()); print(r.tier.short, r.budget_gb, *(f'{t.short}={t.peak_gb}' for t in TIERS))").Trim() -split ' '
$recommended = $fit[0]
$budget = [double]$fit[1]
$needs = @{}
foreach ($pair in $fit[2..($fit.Count - 1)]) { $k, $v = $pair -split '='; $needs[$k] = [double]$v }
$sizes = @($needs.Keys | Sort-Object { $needs[$_] })
if (-not $Model) {
    Say "checking this PC"
    & $Py scripts\model.py list
    Write-Host ""
    if ($Yes) { $Model = $recommended } else {
        while (-not $Model) {
            $answer = (Read-Host "Which model? Type 2b, 4b, 8b or 30b, or press Enter for $recommended").Trim().ToLower()
            if (-not $answer) { $answer = $recommended }
            if ($sizes -notcontains $answer) { Warn "'$answer' is not one of: $($sizes -join ', ')"; continue }
            if ($needs[$answer] -gt $budget) {
                $sure = Read-Host "$answer needs about $($needs[$answer]) GB and this PC has room for about $([math]::Round($budget, 1)) GB - it will be very slow. Use it anyway? [y/N]"
                if ($sure -notmatch '^[Yy]') { continue }
            }
            $Model = $answer
        }
    }
}
Say "installing the $Model model, llama.cpp, and locking the server to this PC"
$installArgs = @('scripts\model.py', 'install', $Model)
if ($Cpu) { $installArgs += '--cpu' }
& $Py @installArgs
if ($LASTEXITCODE -ne 0) { throw "model install did not finish - run the installer again to resume" }

# --- 4. Start menu, desktop, sign-in ---------------------------------------------
$sh = New-Object -ComObject WScript.Shell
$wanted = if ($NoStartup) { $Shortcuts[0..1] } else { $Shortcuts }
foreach ($path in $wanted) {
    $s = $sh.CreateShortcut($path)
    # pythonw: no console window. glance starts the model server itself.
    $s.TargetPath = $Pyw
    $s.Arguments = 'main.py --hud --processor openai'
    $s.WorkingDirectory = $Root
    $s.Description = 'glance - screen to vision model'
    $s.IconLocation = 'C:\Windows\System32\shell32.dll,22'
    $s.Save()
}
Say ("shortcuts: Start menu, desktop" + $(if ($NoStartup) { '' } else { ', and sign-in' }))

# --- 5. Start it now ---------------------------------------------------------------
Get-CimInstance Win32_Process -Filter "Name='python.exe' or Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -like '*main.py*--hud*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }  # pick up the new config
Start-Process -FilePath $Pyw -ArgumentList 'main.py', '--hud', '--processor', 'openai' -WorkingDirectory $Root

Write-Host ""
Write-Host "glance is running - the panel is at the top of the screen." -ForegroundColor Green
Write-Host "  Ctrl+Alt+1 summarize   Ctrl+Alt+2 solve   Ctrl+Alt+3 explain code"
Write-Host "  Ctrl+Alt+4 dashboard   Ctrl+Alt+0 pause   Ctrl+Alt+. show/hide panel"
Write-Host ""
Write-Host "Models:  .venv\Scripts\python scripts\model.py list | use 8b | status"
Write-Host "Logs:    $env:LOCALAPPDATA\glance"
Write-Host "Remove:  .\install.cmd -Uninstall"
