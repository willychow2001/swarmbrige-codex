# Run only after the natural-expiry observer has finished. PowerShell 7.
# No credential reads, copies, volume changes, or Codex service operations.
[CmdletBinding()]
param()
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$clock = [Diagnostics.Stopwatch]::StartNew()
$compose = Join-Path $PSScriptRoot 'compose.yaml'
$events = [Collections.Generic.List[object]]::new()
$containerId = $null
$initiallyRunning = $stopAttempted = $terminal = $restored = $probeEligible = $false
$timeout = $false
$client = $null
$normalization = $null
$failure = $null
$filtered = @()
$clientExit = $null
$stderrNonempty = $null
$admissionGranted = $false

function Emit([string] $Check, [string] $Status, [hashtable] $Details = @{}) {
    $value = @{ check = $Check; status = $Status; milliseconds = $clock.ElapsedMilliseconds }
    foreach ($key in $Details.Keys) { $value[$key] = $Details[$key] }
    $events.Add($value)
    $value | ConvertTo-Json -Depth 7 -Compress | Write-Output
}

function Start-Docker([string[]] $Arguments) {
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = 'docker.exe'
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    foreach ($argument in $Arguments) { [void] $info.ArgumentList.Add($argument) }
    $process = [Diagnostics.Process]::new()
    $process.StartInfo = $info
    if (-not $process.Start()) { throw 'docker_client_start_failed' }
    return @{ process = $process; stdout = $process.StandardOutput.ReadToEndAsync()
        stderr = $process.StandardError.ReadToEndAsync() }
}

function Invoke-Docker([string[]] $Arguments, [int] $LimitMs = 5000) {
    $remaining = 180000 - $clock.ElapsedMilliseconds
    if ($remaining -le 0) { throw 'supervisor_total_deadline' }
    $running = Start-Docker $Arguments
    try {
        $until = $clock.ElapsedMilliseconds + [Math]::Min($LimitMs, $remaining)
        while (-not $running.process.HasExited -and $clock.ElapsedMilliseconds -lt $until) {
            [void] $running.process.WaitForExit(100)
        }
        if (-not $running.process.HasExited) {
            $running.process.Kill()
            [void] $running.process.WaitForExit(500)
            throw 'docker_client_timeout'
        }
        if ($running.process.ExitCode -ne 0) { throw 'docker_command_failed' }
        $until = $clock.ElapsedMilliseconds + 500
        while ((-not $running.stdout.IsCompleted -or -not $running.stderr.IsCompleted) -and
                $clock.ElapsedMilliseconds -lt $until) { Start-Sleep -Milliseconds 20 }
        if (-not $running.stdout.IsCompletedSuccessfully -or -not $running.stderr.IsCompletedSuccessfully) {
            throw 'docker_capture_incomplete'
        }
        return $running.stdout.Result.Trim()
    } finally {
        if (-not $running.process.HasExited) {
            $running.process.Kill()
            [void] $running.process.WaitForExit(500)
        }
        $running.process.Dispose()
    }
}

function Assert-Owned {
    if ($containerId -cnotmatch '^[a-f0-9]{64}$') { throw 'invalid_gemini_container_id' }
    $labels = Invoke-Docker @('inspect', '--format', '{{json .Config.Labels}}', $containerId) |
        ConvertFrom-Json -AsHashtable
    if ($labels['com.docker.compose.project'] -cne 'swarm-phase0' -or
            $labels['com.docker.compose.service'] -cne 'gemini') { throw 'gemini_ownership_mismatch' }
}

function Get-State {
    return (Invoke-Docker @('inspect', '--format',
        '{"running":{{.State.Running}},"pid":{{.State.Pid}},"exit_code":{{.State.ExitCode}}}',
        $containerId) | ConvertFrom-Json -AsHashtable)
}

try {
    $containerId = Invoke-Docker @('compose', '-f', $compose, 'ps', '-q', 'gemini')
    Assert-Owned
    $state = Get-State
    $initiallyRunning = [bool] $state.running
    if (-not $initiallyRunning) { throw 'dedicated_gemini_not_running' }
    $inventoryCode = @'
import json,os
me=os.getpid()
names=[]
for entry in os.listdir('/proc'):
 if entry.isdigit() and int(entry)!=me:
  try:
   with open('/proc/'+entry+'/comm') as f: names.append(f.read().strip())
  except FileNotFoundError: pass
print(json.dumps({'idle':all(x in ('docker-init','sleep') for x in names)}))
'@
    $inventory = Invoke-Docker @('exec', $containerId, 'python3', '-c', $inventoryCode) | ConvertFrom-Json -AsHashtable
    if (-not $inventory.idle) { throw 'dedicated_profile_has_existing_work_do_not_stop' }
    $admissionGranted = $true
    # This is actual host-owned cancel intent, recorded before the probe starts;
    # the trusted probe must separately attest that its signal was delivered.
    Emit 'gemini_supervisor_cancel_intent' 'OBSERVED' @{ sequence = 1; intent = 'cancel this probe job' }
    $client = Start-Docker @('compose', '-f', $compose, 'exec', '-T', 'gemini',
        'python3', '/tmp/live_agy.py', '--model', 'gemini-4-neon-high', '--cancel')
    $until = [Math]::Min(150000, $clock.ElapsedMilliseconds + 150000)
    while (-not $client.process.HasExited -and $clock.ElapsedMilliseconds -lt $until) {
        [void] $client.process.WaitForExit(100)
    }
    if (-not $client.process.HasExited) {
        $timeout = $true
        $client.process.Kill()
        [void] $client.process.WaitForExit(1000)
    }
    if ($client.process.HasExited) { $clientExit = $client.process.ExitCode }
    $captureUntil = $clock.ElapsedMilliseconds + 1000
    while ((-not $client.stdout.IsCompleted -or -not $client.stderr.IsCompleted) -and
            $clock.ElapsedMilliseconds -lt $captureUntil) { Start-Sleep -Milliseconds 50 }
    if ($client.stdout.IsCompletedSuccessfully -and $client.stderr.IsCompletedSuccessfully) {
        $stderrNonempty = -not [string]::IsNullOrWhiteSpace($client.stderr.Result)
        $safeEvents = [Collections.Generic.List[object]]::new()
        $parseErrors = 0
        foreach ($line in ($client.stdout.Result -split '\r?\n')) {
            if ([string]::IsNullOrWhiteSpace($line)) { continue }
            try {
                $item = $line | ConvertFrom-Json -AsHashtable -ErrorAction Stop
                if ($item -isnot [Collections.IDictionary] -or $item.check -notin @(
                    'agy_agent_process_started', 'agy_model_provenance', 'agy_first_content',
                    'agy_live_cancel', 'agy_original_process_group_cleanup', 'agy_new_process_residuals',
                    'agy_native_refresh_diagnostic', 'agy_probe_finished', 'agy_live_probe',
                    'agy_tool_activity', 'agy_profile_admission') -or
                        $item.status -notin @('PASS', 'FAIL', 'BLOCKED', 'INCONCLUSIVE', 'UNVERIFIED',
                            'OBSERVED', 'NOT_OBSERVED', 'UNAVAILABLE')) { $parseErrors++; continue }
                $safe = @{ check = $item.check; status = $item.status }
                foreach ($field in @('deltas', 'characters', 'exit_code', 'count', 'stop_delay_ms',
                    'milliseconds', 'first_delta_ms', 'monotonic_ns')) {
                    if ($item.Contains($field) -and $null -ne $item[$field]) {
                        $number = 0L
                        if ([long]::TryParse([string] $item[$field], [ref] $number)) { $safe[$field] = $number }
                    }
                }
                foreach ($field in @('signal_sent', 'forced_kill', 'model_verified', 'explicit_cancellation_error')) {
                    if ($item.Contains($field) -and $item[$field] -is [bool]) { $safe[$field] = $item[$field] }
                }
                if ($item.Contains('requested_model')) { $safe.exact_model = $item.requested_model -ceq 'gemini-4-neon-high' }
                if ($item.Contains('terminal_status')) {
                    $safe.terminal_status = if ($item.terminal_status -in @('SUCCESS', 'ERROR', 'CANCELLED', 'CANCELED', 'NO_RESULT')) {
                        $item.terminal_status
                    } else { 'UNKNOWN' }
                }
                $safeEvents.Add($safe)
            } catch { $parseErrors++ }
        }
        $filtered = @($safeEvents.ToArray())
        $provenance = @($filtered | Where-Object { $_.check -eq 'agy_model_provenance' })
        $cancel = @($filtered | Where-Object { $_.check -eq 'agy_live_cancel' })
        $cleanup = @($filtered | Where-Object { $_.check -eq 'agy_original_process_group_cleanup' })
        $residual = @($filtered | Where-Object { $_.check -eq 'agy_new_process_residuals' })
        if ($parseErrors -eq 0 -and $provenance.Count -eq 1 -and $cancel.Count -eq 1 -and
                $cleanup.Count -eq 1 -and $residual.Count -eq 1) {
            $observation = $cancel[0]
            $supportedTerminal = $observation.terminal_status -in @('ERROR', 'CANCELLED', 'CANCELED') -or
                ($observation.terminal_status -eq 'NO_RESULT' -and $observation.exit_code -in @(-15, -9))
            $probeEligible = $provenance[0].status -eq 'PASS' -and $provenance[0].exact_model -and
                $observation.exact_model -and $observation.model_verified -and $observation.deltas -gt 0 -and
                $observation.signal_sent -and $supportedTerminal -and $cleanup[0].status -eq 'PASS' -and
                $residual[0].status -eq 'PASS' -and $residual[0].count -eq 0 -and $clientExit -in @(0, 2)
            if (@($filtered | Where-Object { $_.check -in @('agy_tool_activity', 'agy_live_probe', 'agy_profile_admission') }).Count) {
                $probeEligible = $false
            }
            Emit 'gemini_supervisor_terminal_observed' 'OBSERVED' @{ sequence = 2
                signal_sent_attested = [bool] $observation.signal_sent
                provider_status = $observation.terminal_status
                generic_error_is_provider_ack = $false; probe_eligible = $probeEligible }
        }
    }
    # Whole-container stop is required even if client/probe evidence failed.
    Assert-Owned
    $stopAttempted = $true
    [void] (Invoke-Docker @('stop', '--time', '2', $containerId) 5000)
    $state = Get-State
    $terminal = -not $state.running -and $state.pid -eq 0
    Emit 'gemini_supervisor_container_stop' $(if ($terminal) { 'PASS' } else { 'FAIL' }) @{
        running = [bool] $state.running; namespace_init_pid = $state.pid
        all_container_probe_processes_terminal = $terminal }
    if (-not $terminal) { throw 'gemini_container_stop_unverified' }
    if ($probeEligible -and -not $timeout) {
        $observedStatus = $cancel[0].terminal_status
        $providerStatus = switch ($observedStatus) {
            'ERROR' { 'ERROR' }
            'CANCELLED' { 'INTERRUPTED' }
            'CANCELED' { 'INTERRUPTED' }
            default { $null }
        }
        $payload = @{ cancel_sequence = 1; completion_sequence = if ($null -eq $providerStatus) { $null } else { 2 }
            provider_status = $providerStatus; container_terminal = $true; stop_requested = $true } | ConvertTo-Json -Compress
        $code = 'import json,sys; sys.path.insert(0,"/opt/phase0"); from supervisor_outcome import assess_outcome; print(json.dumps(assess_outcome(**json.loads(sys.argv[1]))))'
        $normalized = Invoke-Docker @('run', '--rm', '--network', 'none', '--read-only',
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--pids-limit', '16',
            '--memory', '64m', '--env', 'PYTHONDONTWRITEBYTECODE=1', '--entrypoint', 'python3',
            'swarm-phase0:local', '-c', $code, $payload) 8000 | ConvertFrom-Json -AsHashtable
        $normalization = @{ outcome = if ($normalized.outcome -eq 'cancelled_by_supervisor') { 'cancelled_by_supervisor' } else { 'OTHER' }
            cleanup_verified = $normalized.cleanup_verified -is [bool] -and $normalized.cleanup_verified
            provider_cancel_acknowledged = $normalized.provider_cancel_acknowledged -is [bool] -and $normalized.provider_cancel_acknowledged
            release_profile = $normalized.release_profile -is [bool] -and $normalized.release_profile }
        if ($normalization.outcome -ne 'cancelled_by_supervisor' -or -not $normalization.cleanup_verified -or
                -not $normalization.release_profile -or ($observedStatus -eq 'ERROR' -and $normalization.provider_cancel_acknowledged)) {
            throw 'supervisor_outcome_mismatch'
        }
    }
} catch {
    $failure = $_.Exception.GetType().Name
} finally {
    if ($null -ne $client) {
        try {
            if (-not $client.process.HasExited) { $client.process.Kill(); [void] $client.process.WaitForExit(500) }
        } catch { $failure = 'DockerClientCleanupFailure' }
        $client.process.Dispose()
    }
    # Never restart an unknown container or one that was already down initially.
    if ($null -ne $containerId -and $initiallyRunning -and $admissionGranted) {
        try {
            Assert-Owned
            if (-not $stopAttempted -or -not $terminal) {
                $stopAttempted = $true
                [void] (Invoke-Docker @('stop', '--time', '2', $containerId) 5000)
                $state = Get-State
                $terminal = -not $state.running -and $state.pid -eq 0
            }
            Assert-Owned
            [void] (Invoke-Docker @('start', $containerId) 5000)
            $state = Get-State
            $restored = [bool] $state.running -and $state.pid -gt 0
            Emit 'gemini_owned_service_restored' $(if ($restored) { 'PASS' } else { 'FAIL' }) @{
                preserving_existing_volume = $true; tmp_helpers_must_be_restaged = $true }
        } catch { $failure = 'OwnedGeminiRestoreUnverified' }
    }
}
$passed = $probeEligible -and -not $timeout -and $terminal -and $restored -and
    $null -eq $failure -and $null -ne $normalization
$summary = @{ check = 'gemini_supervisor_cancel'; status = if ($passed) { 'PASS' } else { 'FAIL' }
    timeout = $timeout; failure_type = $failure; client_exit = $clientExit; stderr_nonempty = $stderrNonempty
    stop_verified_before_restart = $terminal; gemini_service_restored = $restored
    normalization = $normalization; native_generic_error_ack_claimed = $false
    credentials_read_by_controller = $false; existing_volume_preserved = $true
    duration_ms = $clock.ElapsedMilliseconds }
try {
    $path = Join-Path $PSScriptRoot 'results/gemini-supervisor-cancel.json'
    [void] (New-Item -ItemType Directory -Path (Split-Path -Parent $path) -Force)
    @{ summary = $summary; events = @($events.ToArray()); probe_events = $filtered } |
        ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $path -Encoding utf8
} catch { $passed = $false; $summary.status = 'FAIL'; $summary.artifact_write_failed = $true }
$summary | ConvertTo-Json -Depth 10 -Compress | Write-Output
if ($passed) { exit 0 } else { exit 2 }
