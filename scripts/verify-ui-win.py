#!/usr/bin/env python3
"""UI Automation-driven verification for Windows apps.

Subcommands (same contract as the macOS skill's verify-ui.py):
  dump  <exe> [window]              print the UIA tree of a window
  probe <exe> <text> [window]       report whether a node contains <text> (never clicks)
  click <exe> <text> [window]       invoke the node containing <text>
  wait  <exe> <text> <timeout> [window]  wait for a node containing <text> (never clicks)

<window> is a 1-based index into the process's top-level windows, or a substring
of the window title.

Runs through Windows PowerShell + .NET System.Windows.Automation, so it needs no
pip installs. The console must run at the same integrity level as the target
(UIPI blocks an unprivileged process from driving an elevated window).
"""
import base64
import subprocess
import sys
import time

PS = r"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$Exe = '__EXE__'; $Mode = '__MODE__'; $Text = '__TEXT__'; $Win = '__WIN__'; $TimeoutSec = __TIMEOUT__

$proc = Get-Process -Name ([IO.Path]::GetFileNameWithoutExtension($Exe)) -ErrorAction SilentlyContinue |
        Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
if (-not $proc) { Write-Output "ERROR no window for $Exe"; exit 1 }

$root = [System.Windows.Automation.AutomationElement]::FromHandle($proc.MainWindowHandle)
$kids = $root.FindAll([System.Windows.Automation.TreeScope]::Children,
                      [System.Windows.Automation.Condition]::TrueCondition)
$windows = @($root) + @($kids)

function Pick-Window($w) {
    if (-not $w) { return $windows[0] }
    if ($w -match '^\d+$') {
        $i = [int]$w - 1
        if ($i -ge 0 -and $i -lt $windows.Count) { return $windows[$i] }
        return $null
    }
    foreach ($e in $windows) {
        $n = $e.Current.Name
        if ($n -and $n.Contains($w)) { return $e }
    }
    return $null
}

function Find-Node($el, $t, $d) {
    if ($d -gt 12) { return $null }
    $n = $el.Current.Name
    if ($n -and $n.Contains($t)) { return $el }
    $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    $c = $walker.GetFirstChild($el)
    while ($c -ne $null) {
        $hit = Find-Node $c $t ($d + 1)
        if ($hit) { return $hit }
        $c = $walker.GetNextSibling($c)
    }
    return $null
}

$win = Pick-Window $Win
if (-not $win) { Write-Output "ERROR window $Win not found"; exit 1 }

switch ($Mode) {
    'dump' {
        $out = New-Object System.Collections.ArrayList
        function Dump($el, $d) {
            if ($d -gt 12) { return }
            $v = ''
            try {
                $vp = $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
                $v = $vp.Current.Value
            } catch {}
            [void]$out.Add(('  ' * $d) + $el.Current.ControlType.ProgrammaticName +
                ' name=[' + $el.Current.Name + '] value=[' + $v + ']')
            $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
            $c = $walker.GetFirstChild($el)
            while ($c -ne $null) { Dump $c ($d + 1); $c = $walker.GetNextSibling($c) }
        }
        Dump $win 0
        $out -join "`n"
        exit 0
    }
    'probe' {
        if (Find-Node $win $Text 0) { Write-Output "FOUND $Text"; exit 0 }
        Write-Output "NOTFOUND $Text"
        exit 1
    }
    'find' {
        $hit = Find-Node $win $Text 0
        if (-not $hit) { Write-Output "NOTFOUND $Text"; exit 1 }
        try {
            $ip = $hit.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
            $ip.Invoke()
            Write-Output "CLICKED $Text"
            exit 0
        } catch {
            Write-Output "ERROR no InvokePattern on $Text"
            exit 1
        }
    }
    'wait' {
        $deadline = (Get-Date).AddSeconds($TimeoutSec)
        while ((Get-Date) -lt $deadline) {
            if (Find-Node $win $Text 0) { Write-Output "FOUND $Text"; exit 0 }
            Start-Sleep -Milliseconds 500
        }
        Write-Output "TIMEOUT $Text"
        exit 1
    }
    default { Write-Output "ERROR unknown mode $Mode"; exit 2 }
}
"""


def _ps_quote(v: str) -> str:
    return "'" + v.replace("'", "''") + "'"


def run_ps(args: list[str], timeout: float = 60) -> str:
    # Values are substituted into the script as PowerShell literals, so the
    # command line carries no user text to quote.
    script = PS
    exe = args[0]
    mode = args[1]
    text = args[2] if len(args) > 2 else ""
    win = args[3] if len(args) > 3 else ""
    timeout_sec = args[4] if len(args) > 4 else "5"
    for token, value in (
        ("__EXE__", exe), ("__MODE__", mode), ("__TEXT__", text),
        ("__WIN__", win), ("__TIMEOUT__", timeout_sec),
    ):
        script = script.replace(token, _ps_quote(value))
    enc = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    cmd = [
        "powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-EncodedCommand", enc,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return "ERROR powershell not found"
    except subprocess.TimeoutExpired:
        return "TIMEOUT"
    out = (r.stdout or "").strip()
    if r.returncode != 0 and not out:
        out = f"ERROR rc={r.returncode} {(r.stderr or '').strip()}"
    return out


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    mode, app = argv[1], argv[2]
    if mode == "dump":
        out = run_ps([app, "dump", "", argv[3] if len(argv) > 3 else ""])
        print(out)
        return 1 if out.startswith(("ERROR", "TIMEOUT")) else 0
    if mode == "probe":
        if len(argv) < 4:
            print(__doc__)
            return 2
        out = run_ps([app, "probe", argv[3], argv[4] if len(argv) > 4 else ""])
        print(out)
        return 0 if out.startswith("FOUND") else 1
    if mode == "click":
        if len(argv) < 4:
            print(__doc__)
            return 2
        out = run_ps([app, "find", argv[3], argv[4] if len(argv) > 4 else ""])
        print(out)
        return 0 if out.startswith("CLICKED") else 1
    if mode == "wait":
        if len(argv) < 5:
            print(__doc__)
            return 2
        out = run_ps([app, "wait", argv[3], argv[5] if len(argv) > 5 else "", argv[4]])
        print(out)
        return 0 if out.startswith("FOUND") else 1
    print(f"unknown mode: {mode}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
