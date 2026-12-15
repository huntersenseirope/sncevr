# Installs REA (morluto/rea, MIT licence) on the Windows PC with what is needed for APKs:
# Node.js, JDK, JADX headless 0.7.1 and Apktool 3.0.2 in %LOCALAPPDATA%\rea (folder shared
# by all the repos). All free, no administrator needed. Once per PC.
#
# From PowerShell, in the folder of any of the repos:
#   powershell -ExecutionPolicy Bypass -File .claude\rea\install-windows.ps1
# From Claude Code (no questions; Claude Desktop is registered only if it is closed):
#   powershell -ExecutionPolicy Bypass -File .claude\rea\install-windows.ps1 -NoPrompt
#
# Afterwards:
#   - Claude Code: in every repo the `rea` server of .mcp.json (node .claude/rea/rea.mjs) finds
#     JADX and Apktool by itself; restart Claude Code.
#   - Claude Desktop: REA is registered there too (normal chats); restart Claude Desktop.

param([switch]$NoPrompt)

$ErrorActionPreference = 'Stop'

$ReaVersion  = '6.10.1'
$Families    = 'android,apktool,artifact,adb,flutter'
$JadxUrl     = 'https://github.com/1013503897/jadx-headless-mcp/releases/download/v0.7.1/jadx-headless-mcp-0.7.1-all.jar'
$JadxSha256  = '6E5EACF500B64292BFB73C49797C1958F6EE44646E43E868039AE7FEB573FF75'
$ApktoolUrl  = 'https://github.com/iBotPeaches/Apktool/releases/download/v3.0.2/apktool_3.0.2.jar'
$ApktoolSha  = 'EEE4669A704A14E0623407E6701B0B91887E61E1E4049CB7A82833E14AE8B5FD'
$ToolDir     = Join-Path $env:LOCALAPPDATA 'rea'

function Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }

function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user    = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = "$machine;$user"
}

function Set-UserEnv($name, $value) {
    [Environment]::SetEnvironmentVariable($name, $value, 'User')
    Set-Item -Path "Env:$name" -Value $value
    Write-Host "  $name = $value"
}

function Winget-Install($id) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "winget not found: install «App Installer» from the Microsoft Store and try again."
    }
    winget install --id $id -e --silent --accept-source-agreements --accept-package-agreements
    Refresh-Path
}

function Get-Checked($url, $file, $sha) {
    if (-not (Test-Path $file) -or (Get-FileHash $file -Algorithm SHA256).Hash -ne $sha) {
        Invoke-WebRequest -Uri $url -OutFile $file -UseBasicParsing
    }
    $hash = (Get-FileHash $file -Algorithm SHA256).Hash
    if ($hash -ne $sha) {
        Remove-Item $file
        throw "The SHA-256 of $(Split-Path $file -Leaf) does not match ($hash): file discarded."
    }
    Write-Host "  $file"
}

# REA requires Node ^22.23.4, ^24.22.1 or >=26.12.1.
function Node-Ok {
    $node = Get-Command node -ErrorAction SilentlyContinue
    if (-not $node) { return $false }
    $v = [version]((& node -v).TrimStart('v'))
    return ($v.Major -eq 22 -and $v -ge [version]'22.23.4') -or
           ($v.Major -eq 24 -and $v -ge [version]'24.22.1') -or
           ($v -ge [version]'26.12.1')
}

Step 'Node.js'
if (-not (Node-Ok)) {
    Winget-Install 'OpenJS.NodeJS.LTS'
    if (-not (Node-Ok)) {
        throw "Node.js $(& node -v) is too old for REA: install the latest version 24 from https://nodejs.org and run the script again."
    }
}
Write-Host "  node $(& node -v)"

Step 'JDK (needed by JADX and Apktool)'
if (-not (Get-Command java -ErrorAction SilentlyContinue)) { Winget-Install 'EclipseAdoptium.Temurin.21.JDK' }
$java = (Get-Command java -ErrorAction Stop).Source
if (-not $env:JAVA_HOME -and $java -notmatch 'javapath') {
    Set-UserEnv 'JAVA_HOME' (Split-Path (Split-Path $java -Parent) -Parent)
}
Write-Host "  java: $java"

Step 'JADX headless 0.7.1 and Apktool 3.0.2'
New-Item -ItemType Directory -Force -Path $ToolDir | Out-Null
$jar = Join-Path $ToolDir 'jadx-headless-mcp-0.7.1-all.jar'
Get-Checked $JadxUrl $jar $JadxSha256
$apktoolJar = Join-Path $ToolDir 'apktool.jar'
Get-Checked $ApktoolUrl $apktoolJar $ApktoolSha
$apktool = Join-Path $ToolDir 'apktool.bat'
Set-Content -Path $apktool -Encoding Ascii -Value "@echo off`r`njava -jar `"%~dp0apktool.jar`" %*"
Set-Content -Path (Join-Path $ToolDir '.install-state') -Encoding Ascii -Value "ready $(Get-Date -Format s)"
Set-UserEnv 'REA_JADX_MCP_JAR' $jar
Set-UserEnv 'REA_APKTOOL_COMMAND' $apktool

Step "REA $ReaVersion"
npm install --global "rea-agents@$ReaVersion"
Refresh-Path

Step 'Claude Code'
# Every repo declares REA in .mcp.json with `node .claude/rea/rea.mjs`, which on Windows works
# without cmd /c. An old local registration of this folder (`cmd /c rea mcp`, made by
# AlwaysMu's first script) would take precedence: I remove it, so the repo's one applies.
$repo = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
if (Get-Command claude -ErrorAction SilentlyContinue) {
    Push-Location $repo
    try { claude mcp remove rea --scope local 2>$null | Out-Null } catch { }
    finally { Pop-Location }
    Write-Host '  in every repo: "rea" server from .mcp.json (restart Claude Code)'
} else {
    Write-Host '  Claude Code not found: when you install it, the repos already have REA in .mcp.json.' -ForegroundColor Yellow
}

Step 'Registration in Claude Desktop'
$desktop = $true
# An open Claude Desktop can rewrite its file and lose the registration.
if (Get-Process -Name 'Claude' -ErrorAction SilentlyContinue) {
    if ($NoPrompt) {
        Write-Host '  Claude Desktop is open: skipping it. To register it, close it and run the script again.' -ForegroundColor Yellow
        $desktop = $false
    } else {
        Write-Host '  Claude Desktop is open: close it completely (also from the icon near the clock).' -ForegroundColor Yellow
        while (Get-Process -Name 'Claude' -ErrorAction SilentlyContinue) {
            Read-Host '  Press Enter when it is closed'
        }
    }
}
if ($desktop) {
    $setupArgs = @('setup', '--client', 'claude_desktop', '--tool-families', $Families)
    # Without -NoPrompt, setup shows the changes to the configuration file and asks for confirmation.
    if ($NoPrompt) { $setupArgs += '--yes' }
    & rea @setupArgs
}

Step 'Check'
rea doctor --provider jadx
node (Join-Path $PSScriptRoot 'check.mjs')

Write-Host "`nDone. Restart Claude Code / Claude Desktop. To pull APKs from the phone, connect the" -ForegroundColor Green
Write-Host "phone with USB debugging on (adb is needed: winget install Google.PlatformTools)." -ForegroundColor Green
