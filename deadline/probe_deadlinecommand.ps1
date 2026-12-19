# probe_deadlinecommand.ps1 -- READ-ONLY probe of the Deadline client on this machine.
#
# Runs only Get*/Help/Pools style deadlinecommand calls. It never submits,
# requeues, suspends or changes anything on the farm.
#
# Purpose: find out, on a real artist workstation, what deadlinecommand
# prints (field names, whether -Json works), how long each call takes, and
# which Python / PySide / Edge exist, so the Buffalo farm viewer is built
# against facts rather than documentation.
#
# Output: one text file per run, written to
#   config\flow\current\logs\deadline_probe\   (gitignored: this repo is public)
# falling back to the Desktop if the share is not writable.
#
# Run it with run_probe.bat next to this file. PowerShell 5.1 compatible.

$ErrorActionPreference = 'Continue'
$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$hostName = $env:COMPUTERNAME
$outDir = Join-Path $PSScriptRoot '..\flow\current\logs\deadline_probe'
try {
    New-Item -ItemType Directory -Force -Path $outDir -ErrorAction Stop | Out-Null
    $outFile = Join-Path $outDir ("probe_{0}_{1}.txt" -f $hostName, $stamp)
    Set-Content -Path $outFile -Value '' -Encoding UTF8 -ErrorAction Stop
} catch {
    $outDir = [Environment]::GetFolderPath('Desktop')
    $outFile = Join-Path $outDir ("deadline_probe_{0}_{1}.txt" -f $hostName, $stamp)
    Set-Content -Path $outFile -Value '' -Encoding UTF8
    Write-Host "Share not writable, writing to the Desktop instead." -ForegroundColor Yellow
}

$MaxChars = 300000

function Write-Section([string]$Title, [string]$Body) {
    $line = '=' * 78
    $text = "`r`n$line`r`n## $Title`r`n$line`r`n"
    if ($Body -ne $null) {
        if ($Body.Length -gt $MaxChars) {
            $text += $Body.Substring(0, $MaxChars)
            $text += "`r`n... [TRUNCATED: $($Body.Length) chars total, first $MaxChars kept]"
        } else {
            $text += $Body
        }
    }
    Add-Content -Path $outFile -Value $text -Encoding UTF8
    Write-Host "  $Title"
}

function Quote-Arg([string]$a) {
    if ($a -match '[\s"]') { return '"' + ($a -replace '"', '\"') + '"' }
    return $a
}

function Invoke-Exe([string]$Exe, [string[]]$ArgList, [int]$TimeoutSec, [string]$StdIn) {
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $Exe
    $psi.Arguments = (($ArgList | ForEach-Object { Quote-Arg $_ }) -join ' ')
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.RedirectStandardInput = $true
    $psi.CreateNoWindow = $true
    $p = New-Object System.Diagnostics.Process
    $p.StartInfo = $psi
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    try { [void]$p.Start() } catch {
        return [pscustomobject]@{ Out = ''; Err = $_.Exception.Message; Code = 'START_FAILED'; Ms = 0 }
    }
    $outTask = $p.StandardOutput.ReadToEndAsync()
    $errTask = $p.StandardError.ReadToEndAsync()
    if ($StdIn) { $p.StandardInput.Write($StdIn) }
    $p.StandardInput.Close()
    $finished = $p.WaitForExit($TimeoutSec * 1000)
    $code = 'TIMEOUT'
    if ($finished) {
        $p.WaitForExit()
        $code = $p.ExitCode
    } else {
        try { $p.Kill() } catch { }
        [void]$p.WaitForExit(5000)
    }
    $sw.Stop()
    return [pscustomobject]@{ Out = $outTask.Result; Err = $errTask.Result; Code = $code; Ms = $sw.ElapsedMilliseconds }
}

function Probe-DC([string]$Title, [string[]]$ArgList, [int]$TimeoutSec = 120, [string]$StdIn = $null) {
    $r = Invoke-Exe $script:DC $ArgList $TimeoutSec $StdIn
    $head = "command : deadlinecommand $($ArgList -join ' ')`r`nexit    : $($r.Code)`r`ntime_ms : $($r.Ms)`r`nstdout  : $($r.Out.Length) chars`r`n"
    if ($r.Err) { $head += "stderr  :`r`n$($r.Err)`r`n" }
    Write-Section $Title ($head + "----- stdout -----`r`n" + $r.Out)
    return $r
}

function Lines([string]$s) {
    if (-not $s) { return @() }
    return @($s -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne '' })
}

function Newest-Id([string]$s) {
    $ids = @(Lines $s | Where-Object { $_ -match '^[0-9a-fA-F]{24}$' } | Sort-Object -Descending)
    if ($ids.Count -gt 0) { return $ids[0] }
    return $null
}

Write-Host "Buffalo farm probe -> $outFile" -ForegroundColor Cyan

# ---- 1. Machine ------------------------------------------------------------
$machine = @(
    "computer      : $hostName"
    "windows user  : $([Environment]::UserName)"
    "os            : $([Environment]::OSVersion.VersionString)"
    "powershell    : $($PSVersionTable.PSVersion)"
    "DEADLINE_PATH : $env:DEADLINE_PATH"
    "script dir    : $PSScriptRoot"
) -join "`r`n"
Write-Section 'machine' $machine

# ---- 2. Find deadlinecommand ----------------------------------------------
$cands = @()
if ($env:DEADLINE_PATH) { $cands += (Join-Path $env:DEADLINE_PATH 'deadlinecommand.exe') }
$cands += 'C:\Program Files\Thinkbox\Deadline10\bin\deadlinecommand.exe'
$onPath = Get-Command deadlinecommand.exe -ErrorAction SilentlyContinue
if ($onPath) { $cands += $onPath.Source }
$script:DC = $null
foreach ($c in $cands) { if ($c -and (Test-Path $c)) { $script:DC = $c; break } }
Write-Section 'deadlinecommand location' ("candidates:`r`n  " + ($cands -join "`r`n  ") + "`r`nchosen: $script:DC")

# ---- 3. Python / GUI toolkits / Edge --------------------------------------
$pyCode = @'
import sys, importlib
print("version ", sys.version.split()[0])
print("exe     ", sys.executable)
for m in ("tkinter", "PySide6", "PySide2", "yaml"):
    try:
        importlib.import_module(m)
        print("import  ", m, "yes")
    except Exception as e:
        print("import  ", m, "no", type(e).__name__)
'@
$pyFile = Join-Path $env:TEMP 'buf_probe_python.py'
Set-Content -Path $pyFile -Value $pyCode -Encoding ASCII

$pyExes = @()
foreach ($n in @('py.exe', 'python.exe', 'python3.exe')) {
    Get-Command $n -All -ErrorAction SilentlyContinue | ForEach-Object { $pyExes += $_.Source }
}
$searchRoots = @()
if ($env:DEADLINE_PATH) { $searchRoots += (Split-Path $env:DEADLINE_PATH -Parent) }
$searchRoots += @('C:\Program Files\Thinkbox', 'C:\Program Files\Shotgun', "$env:LOCALAPPDATA\Programs\Python")
$searchRoots += @(Get-ChildItem 'C:\Program Files' -Directory -Filter 'Python3*' -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
$searchRoots += @(Get-ChildItem 'C:\Program Files' -Directory -Filter 'Nuke*' -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
foreach ($root in ($searchRoots | Select-Object -Unique)) {
    if (Test-Path $root) {
        Get-ChildItem $root -Recurse -Depth 3 -Filter 'python.exe' -ErrorAction SilentlyContinue |
            ForEach-Object { $pyExes += $_.FullName }
    }
}
$pyReport = "search roots:`r`n  " + (($searchRoots | Select-Object -Unique) -join "`r`n  ") + "`r`n"
foreach ($exe in ($pyExes | Select-Object -Unique)) {
    $argList = @($pyFile)
    if ($exe -like '*\py.exe') { $argList = @('-3', $pyFile) }
    $r = Invoke-Exe $exe $argList 30 $null
    $pyReport += "`r`n--- $exe  (exit $($r.Code), $($r.Ms) ms)`r`n$($r.Out)$($r.Err)"
}
$edges = @('C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe', 'C:\Program Files\Microsoft\Edge\Application\msedge.exe')
foreach ($e in $edges) { $pyReport += "`r`nedge $e : $(Test-Path $e)" }
Write-Section 'python and gui toolkits' $pyReport

if (-not $script:DC) {
    Write-Section 'STOP' 'deadlinecommand.exe not found; nothing farm-side was probed.'
    Write-Host "deadlinecommand.exe not found. Results: $outFile" -ForegroundColor Red
    exit 1
}

# ---- 4. deadlinecommand basics --------------------------------------------
Probe-DC 'help (full command list for this version)' @('-Help') | Out-Null
foreach ($k in @('NetworkRoot', 'ConnectionType', 'ProxyRoot', 'UserName')) {
    Probe-DC "ini setting $k" @('-GetIniFileSetting', $k) 60 | Out-Null
}
Probe-DC 'json mode check: -Json -Pools' @('-Json', '-Pools') | Out-Null
Probe-DC 'groups' @('-Json', '-Groups') | Out-Null

# Interactive mode: can one long-lived deadlinecommand answer several queries?
Probe-DC 'interactive mode: -Prompt with stdin' @('-Prompt') 60 ("Json`r`nPools`r`nGroups`r`nExit`r`n") | Out-Null

# ---- 5. Jobs ---------------------------------------------------------------
$ids = Probe-DC 'all job ids' @('-GetJobIds') 180
$newest = Newest-Id $ids.Out
$me = [Environment]::UserName
$mine = Probe-DC "job ids for UserName=$me" @('-GetJobIdsFilterAnd', "UserName=$me") 180
$failed = Probe-DC 'job ids with Status=Failed' @('-GetJobIdsFilter', 'Status=Failed') 180
$failedId = Newest-Id $failed.Out

# The call a refresh would actually make, timed. Counted below.
$all = Probe-DC 'ALL jobs as JSON (refresh candidate)' @('-Json', '-GetJobs') 300
try {
    $parsed = $all.Out | ConvertFrom-Json
    $cnt = @($parsed.result).Count
    $keys = ''
    if ($cnt -gt 0) { $keys = (@($parsed.result)[0].PSObject.Properties.Name -join ', ') }
    Write-Section 'ALL jobs JSON: parse check' "ok: $($parsed.ok)`r`njobs: $cnt`r`nfirst job top-level keys: $keys"
} catch {
    Write-Section 'ALL jobs JSON: parse check' "did not parse as JSON: $($_.Exception.Message)"
}

$sampleIds = @($newest, $failedId) | Where-Object { $_ } | Select-Object -Unique
foreach ($id in $sampleIds) {
    Probe-DC "job $id : -Json -GetJob" @('-Json', '-GetJob', $id) | Out-Null
    Probe-DC "job $id : -GetJob ini" @('-GetJob', $id, 'True') | Out-Null
    Probe-DC "job $id : -Json -GetJobTasks" @('-Json', '-GetJobTasks', $id) | Out-Null
    Probe-DC "job $id : -GetJobTasks ini" @('-GetJobTasks', $id, 'True') | Out-Null
    Probe-DC "job $id : -GetJobDetails" @('-GetJobDetails', $id) | Out-Null
    $logs = Probe-DC "job $id : log report filenames" @('-GetJobLogReportFilenames', $id)
    $errs = Probe-DC "job $id : error report filenames" @('-GetJobErrorReportFilenames', $id)
    foreach ($pair in @(@('log', $logs), @('error', $errs))) {
        $first = @(Lines $pair[1].Out | Where-Object { $_ -match '\.(txt|log|bz2)$' -or (Test-Path $_ -ErrorAction SilentlyContinue) }) | Select-Object -First 1
        if ($first -and (Test-Path $first)) {
            $body = "path: $first`r`n"
            if ($first -like '*.bz2') { $body += '(compressed .bz2, not read)' }
            else { $body += ((Get-Content $first -TotalCount 80 -ErrorAction SilentlyContinue) -join "`r`n") }
            Write-Section "job $id : first $($pair[0]) report (80 lines)" $body
        } elseif ($first) {
            Write-Section "job $id : first $($pair[0]) report" "listed but not readable from here: $first"
        }
    }
}

Write-Section 'done' "Finished $(Get-Date -Format s)"
Write-Host ""
Write-Host "Done. Results: $outFile" -ForegroundColor Green
