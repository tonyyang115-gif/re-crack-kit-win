#requires -Version 5
<#
.SYNOPSIS
    re-crack-kit-win 工具链补齐脚本（幂等）。

.DESCRIPTION
    在一台新机器上安装技能后运行本脚本，即可补齐技能所需的 Python / UIA / 反编译工具链。
    已有工具不会重装；缺失的按 order 依次安装并验证。

.PARAMETER WithGhidra
    额外安装 Ghidra（约 550MB，需 JDK 21）。默认跳过。

.PARAMETER Proxy
    下载时使用的 HTTP 代理，例如 http://127.0.0.1:7890。默认自动探测系统代理。

.PARAMETER VerifyOnly
    只检查并打印状态，不安装。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File install-toolchain.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File install-toolchain.ps1 -WithGhidra -Proxy http://127.0.0.1:7890
#>
[CmdletBinding()]
param(
    [switch]$WithGhidra,
    [string]$Proxy = '',
    [switch]$VerifyOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

# ---------- 基础路径 ----------
$SkillRoot = Split-Path -Parent $PSScriptRoot
$UserProfileDir = $env:USERPROFILE
$ToolsDir = Join-Path $UserProfileDir 'Tools'
$WingetPackages = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
$Results = New-Object System.Collections.Generic.List[object]

function Add-Result {
    param([string]$Tool, [string]$Status, [string]$Detail)
    $script:Results.Add([pscustomobject]@{ Tool = $Tool; Status = $Status; Detail = $Detail })
}

function Test-Cmd {
    param([string]$Name)
    $c = Get-Command $Name -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    return ''
}

function Ensure-Dir {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        New-Item -ItemType Directory -Force -Path $Path | Out-Null
    }
}

function Get-ProxyUrl {
    if (-not [string]::IsNullOrWhiteSpace($Proxy)) { return $Proxy }
    if (-not [string]::IsNullOrWhiteSpace($env:HTTPS_PROXY)) { return $env:HTTPS_PROXY }
    if (-not [string]::IsNullOrWhiteSpace($env:HTTP_PROXY)) { return $env:HTTP_PROXY }
    try {
        $ie = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction Stop
        if ($ie.ProxyEnable -eq 1 -and $ie.ProxyServer) {
            $srv = [string]$ie.ProxyServer
            if ($srv -match '^[a-zA-Z]+://') { return $srv }
            return "http://$srv"
        }
    } catch { }
    return ''
}

function Invoke-Download {
    param([string]$Url, [string]$OutFile, [string]$UseProxy = '')
    $curl = Test-Cmd 'curl.exe'
    if (-not $curl) { $curl = Test-Cmd 'curl' }
    if ($curl) {
        $args = @('-L', '--retry', '5', '--retry-delay', '3', '--retry-all-errors',
                  '--connect-timeout', '20', '--max-time', '1800',
                  '-C', '-', '-o', $OutFile, $Url)
        if ($UseProxy) { $args = @('--proxy', $UseProxy) + $args }
        & $curl @args 2>$null
        return ($LASTEXITCODE -eq 0)
    }
    try {
        if ($UseProxy) {
            Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing -TimeoutSec 1800 -Proxy $UseProxy
        } else {
            Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing -TimeoutSec 1800
        }
        return $true
    } catch {
        return $false
    }
}

function Install-WingetPackage {
    param([string]$Id, [string]$Label)
    $winget = Test-Cmd 'winget.exe'
    if (-not $winget) { $winget = Test-Cmd 'winget' }
    if (-not $winget) { return $false }
    Write-Host "  [winget] $Label ($Id) ..."
    & $winget install --id $Id --exact --silent --accept-package-agreements --accept-source-agreements 2>&1 | Out-Null
    return ($LASTEXITCODE -eq 0)
}

function Update-UserPath {
    param([string[]]$Entries)
    $cur = [Environment]::GetEnvironmentVariable('Path', 'User')
    if ($null -eq $cur) { $cur = '' }
    $parts = @($cur -split ';' | Where-Object { $_ })
    $changed = $false
    foreach ($e in $Entries) {
        if ($e -and ($parts -notcontains $e) -and (Test-Path -LiteralPath $e)) {
            $parts = @($parts) + $e
            $changed = $true
        }
    }
    if ($changed) {
        [Environment]::SetEnvironmentVariable('Path', ($parts -join ';'), 'User')
        Write-Host "  [env] 用户 PATH 已更新"
    }
}

# =====================================================================
# 1. Python（技能脚本要求 >=3.9；DSH 自带 3.12）
# =====================================================================
function Test-PythonOk {
    param([string]$Exe)
    if (-not (Test-Path -LiteralPath $Exe)) { return $false }
    try {
        $v = & $Exe -c "import sys; print(sys.version_info[0]*100+sys.version_info[1])" 2>$null
        return ([int]$v -ge 39)
    } catch { return $false }
}

function Resolve-Python {
    $candidates = @(
        $env:DSH_PYTHON,
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python310\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python39\python.exe'),
        'C:\Program Files\Microsoft\jdk-21.0.13.103-hotspot\..\..\..\..\Program Files\Python312\python.exe'
    )
    # DSH 自带运行时（DeepSeek Harness 桌面版）
    foreach ($root in @(
        (Join-Path $env:LOCALAPPDATA 'Programs\DeepSeek Harness\resources\app\runtime\primary-runtime\dependencies\python'),
        (Join-Path $env:LOCALAPPDATA 'Programs\DeepSeek Harness\resources\runtime\primary-runtime\dependencies\python'),
        (Join-Path $env:USERPROFILE '.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python')
    )) {
        $candidates += (Join-Path $root 'python.exe')
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $candidates += $cmd.Source }
    foreach ($c in $candidates) {
        if ($c -and (Test-PythonOk $c)) { return $c }
    }
    return ''
}

# =====================================================================
# 2. 各工具检测
# =====================================================================
function Find-Strings {
    $c = Test-Cmd 'strings.exe'
    if ($c) { return $c }
    $c = Test-Cmd 'strings'
    if ($c) { return $c }
    $d = Get-ChildItem $WingetPackages -Directory -Filter 'Microsoft.Sysinternals.Strings*' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($d) {
        $e = Join-Path $d.FullName 'strings.exe'
        if (Test-Path -LiteralPath $e) { return $e }
    }
    return ''
}

function Find-Radare2 {
    $c = Test-Cmd 'radare2.exe'; if ($c) { return $c }
    $c = Test-Cmd 'radare2'; if ($c) { return $c }
    foreach ($p in @(
        (Join-Path $ToolsDir 'radare2\bin\radare2.exe'),
        (Join-Path $ToolsDir 'radare2\radare2-6.2.6-w64\bin\radare2.exe')
    )) { if (Test-Path -LiteralPath $p) { return $p } }
    return ''
}

function Find-Jadx {
    $c = Test-Cmd 'jadx.bat'; if ($c) { return $c }
    $c = Test-Cmd 'jadx'; if ($c) { return $c }
    $p = Join-Path $ToolsDir 'jadx\bin\jadx.bat'
    if (Test-Path -LiteralPath $p) { return $p }
    return ''
}

function Find-Apktool {
    $p = Join-Path $ToolsDir 'apktool\apktool.bat'
    if (Test-Path -LiteralPath $p) { return $p }
    $c = Test-Cmd 'apktool.bat'; if ($c) { return $c }
    $c = Test-Cmd 'apktool'; if ($c) { return $c }
    return ''
}

function Find-X64dbg {
    $d = Get-ChildItem $WingetPackages -Directory -Filter 'x64dbg.x64dbg*' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($d) {
        $e = Join-Path $d.FullName 'release\x64\x64dbg.exe'
        if (Test-Path -LiteralPath $e) { return $e }
    }
    foreach ($p in @('C:\Program Files\x64dbg\release\x64\x64dbg.exe',
                      (Join-Path $ToolsDir 'x64dbg\release\x64\x64dbg.exe'))) {
        if (Test-Path -LiteralPath $p) { return $p }
    }
    return ''
}

function Find-Java {
    if ($env:JAVA_HOME) {
        $e = Join-Path $env:JAVA_HOME 'bin\java.exe'
        if (Test-Path -LiteralPath $e) { return $e }
    }
    foreach ($p in @(
        'C:\Program Files\Microsoft\jdk-21.0.13.103-hotspot\bin\java.exe',
        (Join-Path $ToolsDir 'jdk-21\bin\java.exe')
    )) { if (Test-Path -LiteralPath $p) { return $p } }
    return (Test-Cmd 'java.exe')
}

function Find-Ghidra {
    $d = Get-ChildItem $ToolsDir -Directory -Filter 'ghidra_*' -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
    if ($d) {
        $e = Join-Path $d.FullName 'support\analyzeHeadless.bat'
        if (Test-Path -LiteralPath $e) { return $e }
    }
    return ''
}

# =====================================================================
# 3. 安装动作
# =====================================================================
$proxyUrl = Get-ProxyUrl

Write-Host '=== 一、检查现有工具 ==='

# Python
$py = Resolve-Python
if ($py) { Add-Result 'python>=3.9' 'OK' $py } else { Add-Result 'python>=3.9' 'MISSING' '需 Python 3.9+（DSH 自带 Python 即可）' }

# strings
$strings = Find-Strings
if ($strings) { Add-Result 'strings (Sysinternals)' 'OK' $strings }
elseif (-not $VerifyOnly) {
    Install-WingetPackage -Id 'Microsoft.Sysinternals.Strings' -Label 'Sysinternals Strings' | Out-Null
    $strings = Find-Strings
    if ($strings) { Add-Result 'strings (Sysinternals)' 'INSTALLED' $strings } else { Add-Result 'strings (Sysinternals)' 'MISSING' 'winget 安装失败' }
} else { Add-Result 'strings (Sysinternals)' 'MISSING' '' }

# radare2
$r2 = Find-Radare2
if ($r2) { Add-Result 'radare2' 'OK' $r2 }
elseif (-not $VerifyOnly) {
    $ok = Install-WingetPackage -Id 'RadareOrg.Radare2' -Label 'radare2'
    if (-not $ok) {
        Write-Host '  [download] radare2 winget 失败，改直连下载 ...'
        $zip = Join-Path $env:TEMP 'radare2-w64.zip'
        $u = 'https://github.com/radareorg/radare2/releases/download/6.2.6/radare2-6.2.6-w64.zip'
        if (Invoke-Download -Url $u -OutFile $zip -UseProxy $proxyUrl) {
            Expand-Archive -LiteralPath $zip -DestinationPath (Join-Path $ToolsDir 'radare2') -Force
            $inner = Get-ChildItem (Join-Path $ToolsDir 'radare2') -Directory | Select-Object -First 1
            if ($inner) {
                $bin = Join-Path $ToolsDir 'radare2\bin'
                Ensure-Dir $bin
                Copy-Item (Join-Path $inner.FullName 'bin\*') $bin -Force
            }
            $ok = $true
        }
    }
    $r2 = Find-Radare2
    if ($r2) { Add-Result 'radare2' 'INSTALLED' $r2 } else { Add-Result 'radare2' 'MISSING' 'github.com 不可达' }
} else { Add-Result 'radare2' 'MISSING' '' }

# OpenJDK
$java = Find-Java
if ($java) { Add-Result 'java (JDK)' 'OK' $java }
elseif (-not $VerifyOnly) {
    $ok = Install-WingetPackage -Id 'Microsoft.OpenJDK.21' -Label 'OpenJDK 21'
    $java = Find-Java
    if ($java) { Add-Result 'java (JDK)' 'INSTALLED' $java } else { Add-Result 'java (JDK)' 'MISSING' 'winget 安装失败' }
} else { Add-Result 'java (JDK)' 'MISSING' '' }

# jadx
$jadx = Find-Jadx
if ($jadx) { Add-Result 'jadx' 'OK' $jadx }
elseif (-not $VerifyOnly) {
    Write-Host '  [download] jadx 1.5.7 ...'
    $zip = Join-Path $env:TEMP 'jadx-1.5.7.zip'
    $u = 'https://github.com/skylot/jadx/releases/download/v1.5.7/jadx-1.5.7.zip'
    $ok = Invoke-Download -Url $u -OutFile $zip -UseProxy $proxyUrl
    if ($ok -and (Test-Path $zip) -and ((Get-Item $zip).Length -gt 60MB)) {
        Ensure-Dir (Join-Path $ToolsDir 'jadx')
        Expand-Archive -LiteralPath $zip -DestinationPath (Join-Path $ToolsDir 'jadx') -Force
    }
    $jadx = Find-Jadx
    if ($jadx) { Add-Result 'jadx' 'INSTALLED' $jadx } else { Add-Result 'jadx' 'MISSING' '' }
} else { Add-Result 'jadx' 'MISSING' '' }

# apktool
$apk = Find-Apktool
if ($apk) { Add-Result 'apktool' 'OK' $apk }
elseif (-not $VerifyOnly) {
    Write-Host '  [download] apktool 3.0.3 jar ...'
    $dir = Join-Path $ToolsDir 'apktool'
    Ensure-Dir $dir
    $jar = Join-Path $dir 'apktool.jar'
    $ok = Invoke-Download -Url 'https://github.com/iBotPeaches/Apktool/releases/download/v3.0.3/apktool_3.0.3.jar' -OutFile $jar -UseProxy $proxyUrl
    if ($ok -and (Test-Path $jar)) {
        $j = $java
        if (-not $j) { $j = 'java' }
        $bat = "@echo off`r`n`"$j`" -jar `"%~dp0apktool.jar`" %*`r`n"
        [IO.File]::WriteAllText((Join-Path $dir 'apktool.bat'), $bat, [Text.Encoding]::ASCII)
    }
    $apk = Find-Apktool
    if ($apk) { Add-Result 'apktool' 'INSTALLED' $apk } else { Add-Result 'apktool' 'MISSING' '' }
} else { Add-Result 'apktool' 'MISSING' '' }

# x64dbg
$x64 = Find-X64dbg
if ($x64) { Add-Result 'x64dbg' 'OK' $x64 }
elseif (-not $VerifyOnly) {
    Install-WingetPackage -Id 'x64dbg.x64dbg' -Label 'x64dbg' | Out-Null
    $x64 = Find-X64dbg
    if ($x64) { Add-Result 'x64dbg' 'INSTALLED' $x64 } else { Add-Result 'x64dbg' 'MISSING' '' }
} else { Add-Result 'x64dbg' 'MISSING' '' }

# Ghidra（可选）
$ghidra = Find-Ghidra
if ($ghidra) { Add-Result 'ghidra (optional)' 'OK' $ghidra }
elseif ($WithGhidra -and -not $VerifyOnly) {
    Write-Host '  [download] Ghidra 12.2（约 550MB）...'
    $dir = Join-Path $ToolsDir 'ghidra'
    Ensure-Dir $dir
    $zip = Join-Path $env:TEMP 'ghidra.zip'
    $u = 'https://github.com/NationalSecurityAgency/ghidra/releases/download/Ghidra_12.2_build/ghidra_12.2_PUBLIC_20261016.zip'
    if (Invoke-Download -Url $u -OutFile $zip -UseProxy $proxyUrl) {
        Expand-Archive -LiteralPath $zip -DestinationPath $dir -Force
    }
    $ghidra = Find-Ghidra
    if ($ghidra) { Add-Result 'ghidra (optional)' 'INSTALLED' $ghidra } else { Add-Result 'ghidra (optional)' 'MISSING' '下载失败' }
} else { Add-Result 'ghidra (optional)' 'SKIP' '加 -WithGhidra 可安装' }

# =====================================================================
# 4. 环境变量（PATH / JAVA_HOME）
# =====================================================================
Update-UserPath @(
    (Join-Path $ToolsDir 'radare2\bin'),
    (Join-Path $ToolsDir 'jadx\bin'),
    (Join-Path $ToolsDir 'apktool')
)
if (-not $env:JAVA_HOME -and $java) {
    $jdkHome = Split-Path -Parent (Split-Path -Parent $java)
    if (Test-Path (Join-Path $jdkHome 'bin\javac.exe')) {
        [Environment]::SetEnvironmentVariable('JAVA_HOME', $jdkHome, 'User')
        $env:JAVA_HOME = $jdkHome
        Write-Host "  [env] 用户 JAVA_HOME = $jdkHome"
    }
}

# =====================================================================
# 5. 验证
# =====================================================================
Write-Host ''
Write-Host '=== 二、结果 ==='
$w = 0
foreach ($r in $Results) {
    $w = [Math]::Max($w, $r.Tool.Length)
}
foreach ($r in $Results) {
    $color = 'Gray'
    if ($r.Status -eq 'OK') { $color = 'Green' }
    elseif ($r.Status -eq 'INSTALLED') { $color = 'Cyan' }
    elseif ($r.Status -eq 'MISSING') { $color = 'Red' }
    Write-Host ("{0,-$($w)}  {1,-10} {2}" -f $r.Tool, $r.Status, $r.Detail) -ForegroundColor $color
}

Write-Host ''
Write-Host '=== 三、功能自检 ==='
if ($py) {
    $selftest = Join-Path $SkillRoot 'scripts\patcher_win.py'
    if (Test-Path $selftest) {
        & $py $selftest selftest 2>&1 | Select-Object -Last 2
        if ($LASTEXITCODE -eq 0) { Write-Host 'patcher_win.py selftest: OK' -ForegroundColor Green }
        else { Write-Host 'patcher_win.py selftest: FAIL' -ForegroundColor Red }
    }
}
if ($r2) {
    & $r2 -v 2>&1 | Select-Object -First 1
}
if ($java) { & $java -version 2>&1 | Select-Object -First 1 }

$missing = @($Results | Where-Object { $_.Status -eq 'MISSING' })
if ($missing.Count -eq 0) {
    Write-Host ''
    Write-Host '全部必需工具已就绪。' -ForegroundColor Green
    exit 0
} else {
    Write-Host ''
    Write-Host "缺失 $($missing.Count) 项：$((($missing | ForEach-Object { $_.Tool }) -join ', '))" -ForegroundColor Yellow
    exit 1
}
