# Run only inside the explicitly authorized Phase 0 verification session.
# Captures sanitized probe events; never writes raw stdout or stderr.
[CmdletBinding()]
param(
    [ValidateSet('/tmp', '/opt/phase0')]
    [string] $ProbeDirectory = '/tmp'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Write-Event([object] $Value) {
    $Value | ConvertTo-Json -Depth 8 -Compress | Write-Output
}

$clock = [System.Diagnostics.Stopwatch]::StartNew()
$composePath = Join-Path $PSScriptRoot 'compose.yaml'
$repoPath = Split-Path -Parent $PSScriptRoot
$outputPath = Join-Path $PSScriptRoot 'results/concurrency.json'
$records = [System.Collections.Generic.List[object]]::new()
$timedOut = $false
$overlapObserved = $false
$firstOverlapMs = $null
$lastOverlapMs = $null
$controllerError = $null
$allPassed = $false

$definitions = @(
    @{ role = 'codex'; service = 'worker'; probe = "$ProbeDirectory/live_codex.py"; model = 'gpt-6.2-sol'; prefix = 'codex' },
    @{ role = 'gemini'; service = 'gemini'; probe = "$ProbeDirectory/live_agy.py"; model = 'gemini-4-neon-high'; prefix = 'agy' }
)

try {
    foreach ($definition in $definitions) {
        $startInfo = [System.Diagnostics.ProcessStartInfo]::new()
        $startInfo.FileName = 'docker.exe'
        $startInfo.UseShellExecute = $false
        $startInfo.CreateNoWindow = $true
        $startInfo.RedirectStandardOutput = $true
        $startInfo.RedirectStandardError = $true
        $startInfo.WorkingDirectory = $repoPath
        foreach ($argument in @('compose', '-f', $composePath, 'exec', '-T',
                $definition.service, 'python3', $definition.probe, '--model', $definition.model)) {
            [void] $startInfo.ArgumentList.Add($argument)
        }
        $process = [System.Diagnostics.Process]::new()
        $process.StartInfo = $startInfo
        $record = @{
            definition = $definition; process = $process; started = $false
            start_before_ms = $null; start_after_ms = $null
            exit_observed_ms = $null; last_alive_ms = $null
            stdout_task = $null; stderr_task = $null; captured = $false
            exit_code = $null; stderr_nonempty = $null; events = @()
            parse_errors = 0; passed = $false
        }
        $records.Add($record)
        $record.start_before_ms = $clock.ElapsedMilliseconds
        if (-not $process.Start()) { throw 'client_start_failed' }
        $record.started = $true
        $record.start_after_ms = $clock.ElapsedMilliseconds
        $record.stdout_task = $process.StandardOutput.ReadToEndAsync()
        $record.stderr_task = $process.StandardError.ReadToEndAsync()
        Write-Event @{
            check = 'concurrency_client_started'; role = $definition.role; model = $definition.model
            milliseconds = $record.start_after_ms
        }
    }

    while (@($records | Where-Object { $null -eq $_.exit_observed_ms }).Count -gt 0) {
        if ($clock.Elapsed.TotalSeconds -ge 180) { $timedOut = $true; break }
        $bothAlive = $true
        $sampleStarted = $clock.ElapsedMilliseconds
        foreach ($record in $records) {
            if ($null -ne $record.exit_observed_ms) { $bothAlive = $false; continue }
            if ($record.process.HasExited) {
                $record.exit_observed_ms = $clock.ElapsedMilliseconds
                $record.exit_code = $record.process.ExitCode
                $bothAlive = $false
            } else {
                $record.last_alive_ms = $clock.ElapsedMilliseconds
            }
        }
        # Both clients were already started. Observing each still alive proves
        # intersecting lifetimes; end timestamps below are observation bounds.
        if ($bothAlive) {
            $overlapObserved = $true
            if ($null -eq $firstOverlapMs) { $firstOverlapMs = $sampleStarted }
            $lastOverlapMs = $sampleStarted
        }
        if (@($records | Where-Object { $null -eq $_.exit_observed_ms }).Count -gt 0) {
            Start-Sleep -Milliseconds 100
        }
    }
} catch {
    # Exception messages can contain paths or subprocess data: retain type only.
    $controllerError = $_.Exception.GetType().Name
} finally {
    foreach ($record in $records) {
        if (-not $record.started) { continue }
        try {
            if (-not $record.process.HasExited) {
                $record.process.Kill() # Docker CLI only, not the in-container probe.
                [void] $record.process.WaitForExit(1000)
            }
            if ($record.process.HasExited) {
                if ($null -eq $record.exit_observed_ms) {
                    $record.exit_observed_ms = $clock.ElapsedMilliseconds
                }
                $record.exit_code = $record.process.ExitCode
            }
            $captureDeadline = $clock.ElapsedMilliseconds + 2000
            while ((-not $record.stdout_task.IsCompleted -or -not $record.stderr_task.IsCompleted) -and
                    $clock.ElapsedMilliseconds -lt $captureDeadline) {
                Start-Sleep -Milliseconds 50
            }
            if ($record.stdout_task.IsCompletedSuccessfully -and $record.stderr_task.IsCompletedSuccessfully) {
                $record.captured = $true
                $record.stderr_nonempty = -not [string]::IsNullOrWhiteSpace($record.stderr_task.Result)
                $filtered = [System.Collections.Generic.List[object]]::new()
                foreach ($line in ($record.stdout_task.Result -split '\r?\n')) {
                    if ([string]::IsNullOrWhiteSpace($line)) { continue }
                    try {
                        $entry = $line | ConvertFrom-Json -AsHashtable -ErrorAction Stop
                        $allowedChecks = @(
                            'codex_model_discovery', 'codex_model_selection', 'codex_model_provenance',
                            'codex_first_content', 'codex_live_stream', 'codex_original_process_group_cleanup',
                            'codex_probe_tool_activity', 'codex_live_probe', 'agy_model_provenance',
                            'agy_first_content', 'agy_live_stream', 'agy_original_process_group_cleanup',
                            'agy_new_process_residuals', 'agy_tool_activity', 'agy_live_probe',
                            'agy_native_refresh_diagnostic'
                            'codex_agent_process_started', 'codex_probe_finished',
                            'agy_agent_process_started', 'agy_probe_finished'
                        )
                        if ($entry -isnot [System.Collections.IDictionary] -or
                                $entry.check -notin $allowedChecks -or
                                $entry.status -notin @('PASS', 'FAIL', 'BLOCKED', 'INCONCLUSIVE', 'UNVERIFIED', 'OBSERVED', 'SELECTED', 'NOT_OBSERVED', 'UNAVAILABLE')) {
                            $record.parse_errors++; continue
                        }
                        $safe = @{ check = [string] $entry.check; status = [string] $entry.status }
                        foreach ($field in @('milliseconds', 'deltas', 'characters', 'first_delta_ms', 'count', 'event_count', 'monotonic_ns')) {
                            if ($entry.Contains($field) -and $null -ne $entry[$field]) {
                                $number = 0L
                                if ([long]::TryParse([string] $entry[$field], [ref] $number)) {
                                    $safe[$field] = $number
                                }
                            }
                        }
                        $modelField = if ($record.definition.prefix -eq 'codex') { 'model' } else { 'requested_model' }
                        if ($entry.Contains($modelField)) {
                            $safe.model_matches_expected = $entry[$modelField] -ceq $record.definition.model
                        }
                        $filtered.Add($safe)
                    } catch { $record.parse_errors++ }
                }
                $record.events = @($filtered.ToArray())
                $required = @(
                    "$($record.definition.prefix)_model_provenance",
                    "$($record.definition.prefix)_live_stream",
                    "$($record.definition.prefix)_original_process_group_cleanup"
                )
                if ($record.definition.prefix -eq 'agy') { $required += 'agy_new_process_residuals' }
                $checksPassed = $true
                foreach ($check in $required) {
                    $matching = @($record.events | Where-Object { $_.check -eq $check })
                    if ($matching.Count -ne 1 -or $matching[0].status -ne 'PASS') {
                        $checksPassed = $false; continue
                    }
                    if ($check -like '*_model_provenance' -or $check -like '*_live_stream') {
                        if (-not $matching[0].ContainsKey('model_matches_expected') -or
                                -not $matching[0].model_matches_expected) { $checksPassed = $false }
                    }
                }
                $badEvents = @($record.events | Where-Object {
                    $_.status -in @('FAIL', 'BLOCKED', 'INCONCLUSIVE', 'UNVERIFIED')
                })
                $record.passed = $record.exit_code -eq 0 -and $record.parse_errors -eq 0 -and
                    $checksPassed -and $badEvents.Count -eq 0
            }
        } catch {
            $record.passed = $false
            if ($null -eq $controllerError) { $controllerError = $_.Exception.GetType().Name }
        }
        Write-Event @{
            check = 'concurrency_client_completed'; role = $record.definition.role
            status = if ($record.passed -and -not $timedOut) { 'PASS' } else { 'FAIL' }
            exit_code = $record.exit_code; stderr_nonempty = $record.stderr_nonempty
            exit_observed_ms = $record.exit_observed_ms
        }
        $record.process.Dispose()
    }
}

$nativeIntervals = @()
foreach ($record in $records) {
    $prefix = $record.definition.prefix
    $starts = @($record.events | Where-Object { $_.check -eq "${prefix}_agent_process_started" })
    $ends = @($record.events | Where-Object { $_.check -eq "${prefix}_probe_finished" })
    if ($starts.Count -eq 1 -and $ends.Count -eq 1 -and
            $starts[0].ContainsKey('monotonic_ns') -and $ends[0].ContainsKey('monotonic_ns')) {
        $nativeIntervals += @{ start = $starts[0].monotonic_ns; end = $ends[0].monotonic_ns }
    }
}
$nativeOverlapNs = 0L
if ($nativeIntervals.Count -eq 2) {
    $nativeOverlapNs = [Math]::Min($nativeIntervals[0].end, $nativeIntervals[1].end) -
        [Math]::Max($nativeIntervals[0].start, $nativeIntervals[1].start)
}
$nativeOverlap = $nativeIntervals.Count -eq 2 -and $nativeOverlapNs -gt 0
$allPassed = $records.Count -eq 2 -and $overlapObserved -and $nativeOverlap -and -not $timedOut -and
    $null -eq $controllerError -and @($records | Where-Object { -not $_.passed }).Count -eq 0
$summary = @{
    check = 'codex_gemini_concurrency'; status = if ($allPassed) { 'PASS' } else { 'FAIL' }
    overlap_observed = $overlapObserved; first_overlap_sample_ms = $firstOverlapMs
    native_worker_overlap_observed = $nativeOverlap; native_worker_overlap_ms = [Math]::Round($nativeOverlapNs / 1000000.0, 2)
    last_overlap_sample_ms = $lastOverlapMs; timeout = $timedOut; controller_error_type = $controllerError
    timing_scope = 'Overlapping container-agent/probe lifetimes on the shared engine monotonic clock; not proof of simultaneous upstream model generation'
    cancellation_scope = 'Client termination is not server cancellation; agy has a 120s lifetime bound, Codex has request/turn timeouts, and both clean their original process groups'
}
$artifact = @{
    summary = $summary
    clients = @($records | ForEach-Object {
        @{
            role = $_.definition.role; model = $_.definition.model; passed = $_.passed
            start_before_ms = $_.start_before_ms; start_after_ms = $_.start_after_ms
            last_alive_ms = $_.last_alive_ms; exit_observed_ms = $_.exit_observed_ms
            exit_code = $_.exit_code; stderr_nonempty = $_.stderr_nonempty
            capture_complete = $_.captured; parse_errors = $_.parse_errors; events = $_.events
        }
    })
}
try {
    [void] (New-Item -ItemType Directory -Path (Split-Path -Parent $outputPath) -Force)
    $artifact | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $outputPath -Encoding utf8
} catch {
    $allPassed = $false
    $summary.status = 'FAIL'
    $summary.artifact_write_failed = $true
}
Write-Event $summary
if ($allPassed) { exit 0 } else { exit 2 }
