# Separate fresh-login profiles only; controller never reads credentials.
# Requires PowerShell 7. Does not create, stop, or reconfigure service containers.
[CmdletBinding()]
param(
    [ValidateSet('/tmp', '/opt/phase0')]
    [string] $ProbeDirectory = '/tmp'
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$clock = [Diagnostics.Stopwatch]::StartNew()
$composePath = Join-Path $PSScriptRoot 'compose.yaml'
$records = [Collections.Generic.List[object]]::new()
$timeout = $false
$errorType = $null
$overlap = $false
$firstOverlap = $lastOverlap = $null

function Emit([object] $Value) { $Value | ConvertTo-Json -Depth 8 -Compress | Write-Output }

# Fixed Python argv and probes; no shell, credentials, or token plumbing.
# Stage markers let the controller distinguish the two cleanup checks.
$wrapper = @'
import json,subprocess,sys,time
directory=sys.argv[1]
for stage,command in [('refresh',['python3',directory+'/refresh_codex.py']),('access',['python3',directory+'/live_codex.py','--model','gpt-6.2-sol'])]:
 print(json.dumps({'check':'codex_profile_stage','status':'STARTED','stage':stage,'monotonic_ns':time.monotonic_ns()}),flush=True)
 result=subprocess.run(command)
 print(json.dumps({'check':'codex_profile_stage','status':'PASS' if result.returncode==0 else 'FAIL','stage':stage,'monotonic_ns':time.monotonic_ns()}),flush=True)
 if result.returncode: sys.exit(result.returncode)
'@

try {
    foreach ($service in @('worker', 'coordinator')) {
        $info = [Diagnostics.ProcessStartInfo]::new()
        $info.FileName = 'docker.exe'
        $info.UseShellExecute = $false
        $info.CreateNoWindow = $true
        $info.RedirectStandardOutput = $true
        $info.RedirectStandardError = $true
        $info.WorkingDirectory = Split-Path -Parent $PSScriptRoot
        foreach ($argument in @('compose', '-f', $composePath, 'exec', '-T', $service,
                'python3', '-u', '-c', $wrapper, $ProbeDirectory)) { [void] $info.ArgumentList.Add($argument) }
        $process = [Diagnostics.Process]::new()
        $process.StartInfo = $info
        $record = @{
            service = $service; process = $process; started = $false
            started_ms = $null; last_alive_ms = $null; exit_observed_ms = $null
            exit_code = $null; stdout = $null; stderr = $null; captured = $false
            stderr_nonempty = $null; events = @(); parse_errors = 0; passed = $false
            cleanup = 'UNKNOWN'
        }
        $records.Add($record)
        if (-not $process.Start()) { throw 'client_start_failed' }
        $record.started = $true
        $record.started_ms = $clock.ElapsedMilliseconds
        $record.stdout = $process.StandardOutput.ReadToEndAsync()
        $record.stderr = $process.StandardError.ReadToEndAsync()
        Emit @{ check = 'codex_profile_client_started'; service = $service; milliseconds = $record.started_ms }
    }
    while (@($records | Where-Object { $null -eq $_.exit_observed_ms }).Count -gt 0) {
        if ($clock.ElapsedMilliseconds -ge 180000) { $timeout = $true; break }
        $sample = $clock.ElapsedMilliseconds
        $bothAlive = $true
        foreach ($record in $records) {
            if ($null -ne $record.exit_observed_ms) { $bothAlive = $false; continue }
            if ($record.process.HasExited) {
                $record.exit_observed_ms = $clock.ElapsedMilliseconds
                $record.exit_code = $record.process.ExitCode
                $bothAlive = $false
            } else { $record.last_alive_ms = $clock.ElapsedMilliseconds }
        }
        if ($bothAlive) {
            $overlap = $true
            if ($null -eq $firstOverlap) { $firstOverlap = $sample }
            $lastOverlap = $sample
        }
        if (@($records | Where-Object { $null -eq $_.exit_observed_ms }).Count -gt 0) {
            Start-Sleep -Milliseconds 100
        }
    }
} catch { $errorType = $_.Exception.GetType().Name }
finally {
    foreach ($record in $records) {
        if (-not $record.started) { continue }
        try {
            $killedClient = $false
            if (-not $record.process.HasExited) {
                $record.process.Kill()
                $killedClient = $true
                [void] $record.process.WaitForExit(1000)
            }
            if ($record.process.HasExited) {
                $record.exit_code = $record.process.ExitCode
                if ($null -eq $record.exit_observed_ms) { $record.exit_observed_ms = $clock.ElapsedMilliseconds }
            }
            $until = $clock.ElapsedMilliseconds + 2000
            while ((-not $record.stdout.IsCompleted -or -not $record.stderr.IsCompleted) -and
                    $clock.ElapsedMilliseconds -lt $until) { Start-Sleep -Milliseconds 50 }
            if ($record.stdout.IsCompletedSuccessfully -and $record.stderr.IsCompletedSuccessfully) {
                $record.captured = $true
                $record.stderr_nonempty = -not [string]::IsNullOrWhiteSpace($record.stderr.Result)
                $filtered = [Collections.Generic.List[object]]::new()
                $stage = $null
                foreach ($line in ($record.stdout.Result -split '\r?\n')) {
                    if ([string]::IsNullOrWhiteSpace($line)) { continue }
                    try {
                        $item = $line | ConvertFrom-Json -AsHashtable -ErrorAction Stop
                        $known = @('codex_profile_stage', 'codex_native_forced_refresh',
                            'codex_original_process_group_cleanup', 'codex_agent_process_started',
                            'codex_model_discovery', 'codex_model_selection', 'codex_model_provenance',
                            'codex_first_content', 'codex_live_stream', 'codex_probe_finished',
                            'codex_probe_tool_activity', 'codex_live_probe', 'codex_profile_admission')
                        $known += 'codex_provider_error_category'
                        if ($item -isnot [Collections.IDictionary] -or $item.check -notin $known -or
                                $item.status -notin @('PASS', 'FAIL', 'STARTED', 'OBSERVED', 'SELECTED', 'BLOCKED', 'UNVERIFIED', 'INCONCLUSIVE')) {
                            $record.parse_errors++; continue
                        }
                        if ($item.check -eq 'codex_profile_stage') {
                            if ($item.stage -notin @('refresh', 'access')) { $record.parse_errors++; continue }
                            $stage = $item.stage
                        }
                        $safe = @{ check = $item.check; status = $item.status; stage = $stage }
                        if ($item.check -eq 'codex_provider_error_category' -and $item.category -in
                                @('workspace_credits_exhausted','usage_limit','rate_limit','authentication','provider_error_unspecified')) {
                            $safe.category = $item.category
                        }
                        foreach ($field in @('monotonic_ns', 'milliseconds', 'deltas', 'characters', 'first_delta_ms')) {
                            if ($item.Contains($field) -and $null -ne $item[$field]) {
                                $number = 0L
                                if ([long]::TryParse([string] $item[$field], [ref] $number)) { $safe[$field] = $number }
                            }
                        }
                        foreach ($field in @('native_request_succeeded', 'subscription_account',
                            'access_token_changed', 'refresh_token_rotated', 'refresh_marker_changed',
                            'access_expiry_advanced', 'private_file_mode')) {
                            if ($item.Contains($field) -and $item[$field] -is [bool]) { $safe[$field] = $item[$field] }
                        }
                        if ($item.Contains('model')) { $safe.exact_model = $item.model -ceq 'gpt-6.2-sol' }
                        $filtered.Add($safe)
                    } catch { $record.parse_errors++ }
                }
                $record.events = @($filtered.ToArray())
                $valid = $true
                foreach ($required in @(
                    @{ check = 'codex_native_forced_refresh'; stage = 'refresh' },
                    @{ check = 'codex_original_process_group_cleanup'; stage = 'refresh' },
                    @{ check = 'codex_model_provenance'; stage = 'access' },
                    @{ check = 'codex_live_stream'; stage = 'access' },
                    @{ check = 'codex_original_process_group_cleanup'; stage = 'access' }
                )) {
                    $matchingEvents = @($record.events | Where-Object { $_.check -eq $required.check -and $_.stage -eq $required.stage })
                    if ($matchingEvents.Count -ne 1 -or $matchingEvents[0].status -ne 'PASS') { $valid = $false; continue }
                    if ($required.check -in @('codex_model_provenance', 'codex_live_stream') -and
                            (-not $matchingEvents[0].ContainsKey('exact_model') -or -not $matchingEvents[0].exact_model)) { $valid = $false }
                }
                foreach ($expectedStage in @('refresh', 'access')) {
                    foreach ($status in @('STARTED', 'PASS')) {
                        if (@($record.events | Where-Object {
                            $_.check -eq 'codex_profile_stage' -and $_.stage -eq $expectedStage -and $_.status -eq $status
                        }).Count -ne 1) { $valid = $false }
                    }
                }
                $bad = @($record.events | Where-Object { $_.status -in @('FAIL', 'BLOCKED', 'UNVERIFIED', 'INCONCLUSIVE') })
                $record.passed = $valid -and $bad.Count -eq 0 -and $record.parse_errors -eq 0 -and
                    $record.exit_code -eq 0 -and -not $killedClient -and -not $timeout
                if ($record.passed) { $record.cleanup = 'PASS' }
            }
        } catch {
            $record.passed = $false
            if ($null -eq $errorType) { $errorType = $_.Exception.GetType().Name }
        }
        Emit @{ check = 'codex_profile_client_completed'; service = $record.service
            status = if ($record.passed) { 'PASS' } else { 'FAIL' }
            exit_code = $record.exit_code; cleanup = $record.cleanup; stderr_nonempty = $record.stderr_nonempty }
        $record.process.Dispose()
    }
}
$passed = $records.Count -eq 2 -and $overlap -and -not $timeout -and $null -eq $errorType -and
    @($records | Where-Object { -not $_.passed }).Count -eq 0
$summary = @{
    check = 'codex_independent_profiles'; status = if ($passed) { 'PASS' } else { 'FAIL' }
    client_overlap_observed = $overlap; first_overlap_sample_ms = $firstOverlap
    last_overlap_sample_ms = $lastOverlap; timeout = $timeout; controller_error_type = $errorType
    profile_scope = 'two separately logged-in dedicated container profiles; no shared credential file/family race tested'
    timing_scope = 'overlapping Docker exec client lifetimes, sampled every 100ms; not exact upstream OAuth request timing'
    timeout_cleanup = if ($timeout) { 'UNKNOWN; client termination is not server cancellation; supervisor follow-up required' } else { 'See per-profile cleanup' }
    credential_reads_by_controller = $false; existing_services_stopped = $false
}
$artifact = @{ summary = $summary; profiles = @($records | ForEach-Object {
    @{ service = $_.service; started_ms = $_.started_ms; last_alive_ms = $_.last_alive_ms
        exit_observed_ms = $_.exit_observed_ms; exit_code = $_.exit_code
        stderr_nonempty = $_.stderr_nonempty; capture_complete = $_.captured
        parse_errors = $_.parse_errors; passed = $_.passed; cleanup = $_.cleanup; events = $_.events }
}) }
try {
    $path = Join-Path $PSScriptRoot 'results/codex-independent-profiles.json'
    [void] (New-Item -ItemType Directory -Path (Split-Path -Parent $path) -Force)
    $artifact | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $path -Encoding utf8
} catch { $passed = $false; $summary.status = 'FAIL'; $summary.artifact_write_failed = $true }
Emit $summary
if ($passed) { exit 0 } else { exit 2 }
