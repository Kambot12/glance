# glance installer for Windows 10 (2004+) and 11.
#
# From the web - nothing else needed:
#   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Kambot12/glance/main/scripts/install.ps1 | iex"
#
# From a download or clone: double-click install.cmd, or
#   .\install.cmd [-Model 2b|4b|8b|30b] [-Cpu] [-NoStartup] [-Yes]
#   .\install.cmd -Update       get the latest glance, keep model and settings
#   .\install.cmd -Uninstall
#
# It installs Python (through uv) and glance's dependencies, downloads the
# vision model you pick plus llama.cpp to run it, locks the model server to
# this PC with an API key, links glance to it, adds glance to the Start menu
# and to sign-in, and starts it. Safe to re-run: every step checks first, and
# an interrupted download resumes where it stopped. Re-running on an existing
# install keeps the model in use unless you choose another.

param(
    [string]$Model = '',
    [switch]$Cpu,
    [switch]$NoStartup,
    [switch]$Yes,
    [switch]$Update,
    [switch]$Uninstall,
    [string]$Dir = ''
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # PowerShell 5.1's progress bar makes downloads crawl
# GitHub only speaks TLS 1.2+; older .NET defaults can still offer TLS 1.0.
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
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

function Format-Size([double]$n) {
    if ($n -ge 1e9) { '{0:n2} GB' -f ($n / 1e9) } elseif ($n -ge 1e6) { '{0:n0} MB' -f ($n / 1e6) } else { '{0:n0} KB' -f ($n / 1e3) }
}

function Save-Url([string]$Url, [string]$Out, [string]$Label, [int]$Tries = 30) {
    # Downloads with a live progress line and resumes after a dropped
    # connection, like the model downloads do. Invoke-WebRequest showed
    # nothing for minutes on a slow link, which reads as a hang.
    for ($attempt = 1; $attempt -le $Tries; $attempt++) {
        $have = if (Test-Path $Out) { (Get-Item $Out).Length } else { 0 }
        $resp = $null; $in = $null; $fs = $null
        try {
            $req = [System.Net.HttpWebRequest]::Create($Url)
            $req.UserAgent = 'glance-installer'
            $req.Timeout = 60000
            $req.ReadWriteTimeout = 60000
            if ($have -gt 0) { $req.AddRange([long]$have) }
            $resp = $req.GetResponse()
            if ($have -gt 0 -and [int]$resp.StatusCode -ne 206) { $have = 0 }  # range ignored
            $total = if ($resp.ContentLength -ge 0) { $resp.ContentLength + $have } else { -1 }
            $mode = if ($have -gt 0) { [System.IO.FileMode]::Append } else { [System.IO.FileMode]::Create }
            $fs = [System.IO.File]::Open($Out, $mode)
            $in = $resp.GetResponseStream()
            $buf = New-Object byte[] (1MB)
            $t0 = Get-Date; $start = $have; $last = [datetime]::MinValue
            while (($n = $in.Read($buf, 0, $buf.Length)) -gt 0) {
                $fs.Write($buf, 0, $n)
                $have += $n
                $now = Get-Date
                if (($now - $last).TotalSeconds -ge 1) {
                    $rate = ($have - $start) / [math]::Max(($now - $t0).TotalSeconds, 0.001)
                    $line = if ($total -gt 0) {
                        $left = if ($rate -gt 0) { [math]::Ceiling(($total - $have) / $rate) } else { 0 }
                        '  {0}: {1,5:n1}%  {2} of {3}  {4:n1} MB/s  ~{5}s left' -f $Label, (100 * $have / $total), (Format-Size $have), (Format-Size $total), ($rate / 1e6), $left
                    } else {
                        '  {0}: {1}  {2:n1} MB/s' -f $Label, (Format-Size $have), ($rate / 1e6)
                    }
                    Write-Host -NoNewline ("`r" + $line.PadRight(78))
                    $last = $now
                }
            }
            Write-Host ("`r  {0}: done, {1}" -f $Label, (Format-Size $have)).PadRight(79)
            return
        } catch {
            if ($_.Exception.InnerException.Response.StatusCode -eq 416) { Write-Host ''; return }  # already complete
            Write-Host ''
            if ($attempt -eq $Tries) { throw "could not download $Url ($($_.Exception.Message))" }
            $wait = [math]::Min(30, 2 * $attempt)
            Warn "$Label`: connection dropped; resuming in ${wait}s [$attempt/$Tries]"
            Start-Sleep -Seconds $wait
        } finally {
            if ($fs) { $fs.Close() }
            if ($in) { $in.Close() }
            if ($resp) { $resp.Close() }
        }
    }
}

# --- 0. Get the code, when run straight from the web -------------------------
$here = if ($PSScriptRoot) { Split-Path -Parent $PSScriptRoot } else { $null }
function Get-LatestCode([string]$Dest) {
    # The branch's archive, copied over $Dest. config.yaml, .env, .venv and
    # the downloaded models are not in the archive, so an update keeps them.
    Say "downloading the latest glance ($Branch) to $Dest"
    $tmp = Join-Path $env:TEMP "glance-$([guid]::NewGuid().ToString('N'))"
    New-Item -ItemType Directory -Force $tmp | Out-Null
    $zip = Join-Path $tmp 'glance.zip'
    Save-Url "https://github.com/$Repo/archive/refs/heads/$Branch.zip" $zip 'glance'
    Expand-Archive $zip -DestinationPath $tmp -Force
    $src = Get-ChildItem $tmp -Directory | Select-Object -First 1
    New-Item -ItemType Directory -Force $Dest | Out-Null
    Copy-Item -Path (Join-Path $src.FullName '*') -Destination $Dest -Recurse -Force
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
}

function Invoke-NewInstaller([string]$Dest, [hashtable]$Params, [switch]$Unattended) {
    # The script on disk has just been replaced; run the new one, so an
    # update also picks up changes to the installer itself. -Update runs
    # it unattended: no questions, and the model in use is kept.
    $next = @{}
    foreach ($k in $Params.Keys) { if ($k -ne 'Update') { $next[$k] = $Params[$k] } }
    if ($Unattended) { $next['Yes'] = $true }
    & (Join-Path $Dest 'scripts\install.ps1') @next
}

if (-not $here -or -not (Test-Path (Join-Path $here 'main.py'))) {
    $dest = if ($Dir) { $Dir } else { Join-Path $env:LOCALAPPDATA 'Programs\glance' }
    Get-LatestCode $dest
    Invoke-NewInstaller $dest $PSBoundParameters
    return
}
if ($Update) {
    $git = Get-Command git -ErrorAction SilentlyContinue
    if ((Test-Path (Join-Path $here '.git')) -and $git) {
        Say "updating glance with git pull"
        & git -C $here pull --ff-only
        if ($LASTEXITCODE -ne 0) { throw "git pull failed - commit or stash local changes, then run -Update again" }
    } else {
        Get-LatestCode $here
    }
    Invoke-NewInstaller $here $PSBoundParameters -Unattended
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
    # Named by version, so a partial download resumes and an old one is never reused.
    $tmp = Join-Path $env:TEMP "uv-$($rel.tag_name)-x86_64-pc-windows-msvc.zip"
    Save-Url $asset.browser_download_url $tmp 'uv'
    # PowerShell 5.1 returns an octet-stream body as byte[], not text: split
    # as-is it yields "50" (the byte for '2'), and every checksum "failed".
    $body = (Invoke-WebRequest -UseBasicParsing $sumUrl).Content
    if ($body -is [byte[]]) { $body = [System.Text.Encoding]::ASCII.GetString($body) }
    $want = ($body.Trim() -split '\s+')[0]
    if ((Get-FileHash $tmp -Algorithm SHA256).Hash -ne $want.ToUpper()) {
        Remove-Item $tmp -Force
        throw 'the uv download failed its checksum and was deleted; run the installer again'
    }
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
# A running glance has its packages' DLLs open, and Windows will not let uv
# replace an open file - so an update stops it first. Step 5 starts it again.
Get-CimInstance Win32_Process -Filter "Name='python.exe' or Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -like '*main.py*--hud*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
$env:UV_HTTP_TIMEOUT = '180'
$env:UV_HTTP_RETRIES = '10'
Say "installing Python and glance's dependencies"
if (-not (Invoke-Retry { uv sync --python 3.13 --extra hud })) {
    throw "dependency install failed; check the connection and run the installer again"
}

# --- 3. The model ---------------------------------------------------------------
# Check the machine (CPU, RAM, graphics), recommend a size, show them all,
# and let the user choose. Enter takes the recommendation on a fresh install,
# and keeps the model already in use on a re-run or update - an update must
# never quietly swap someone's 4b for the recommended 2b.
$fit = (& $Py -c "from glance.hardware import TIERS, detect, recommend; r = recommend(detect()); print(r.tier.short, r.budget_gb, *(f'{t.short}={t.peak_gb}' for t in TIERS))").Trim() -split ' '
$recommended = $fit[0]
$budget = [double]$fit[1]
$needs = @{}
foreach ($pair in $fit[2..($fit.Count - 1)]) { $k, $v = $pair -split '='; $needs[$k] = [double]$v }
$sizes = @($needs.Keys | Sort-Object { $needs[$_] })
$current = (& $Py -c "from glance.local_model import State; s = State.load(); print(s.model.split(':')[-1] if s else '')").Trim()
$default = if ($current) { $current } else { $recommended }
if (-not $Model) {
    Say "checking this PC"
    & $Py scripts\model.py list
    Write-Host ""
    if ($Yes) { $Model = $default } else {
        $enter = if ($current) { "press Enter to keep $current" } else { "press Enter for $recommended" }
        while (-not $Model) {
            $answer = (Read-Host "Which model? Type 2b, 4b, 8b or 30b, or $enter").Trim().ToLower()
            if (-not $answer) { $answer = $default; if ($current) { $Model = $current; break } }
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
# (step 2 stopped any running glance, so this one loads the new code and config)
Start-Process -FilePath $Pyw -ArgumentList 'main.py', '--hud', '--processor', 'openai' -WorkingDirectory $Root

Write-Host ""
Write-Host "glance is running - the panel is at the top of the screen." -ForegroundColor Green
Write-Host "  Ctrl+Alt+1 summarize   Ctrl+Alt+2 solve   Ctrl+Alt+3 explain code"
Write-Host "  Ctrl+Alt+4 dashboard   Ctrl+Alt+0 pause   Ctrl+Alt+. show/hide panel"
Write-Host "  Ctrl+Alt+, click-through (clicks go to the window underneath)"
Write-Host ""
Write-Host "Models:  .venv\Scripts\python scripts\model.py list | use 8b | status"
Write-Host "Logs:    $env:LOCALAPPDATA\glance"
Write-Host "Update:  .\install.cmd -Update   (in $Root)"
Write-Host "Remove:  .\install.cmd -Uninstall"
