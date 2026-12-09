# Credential-free, disposable container fixtures only. Requires PowerShell 7.
[CmdletBinding()]
param()
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$clock = [Diagnostics.Stopwatch]::StartNew()
$runId = [Guid]::NewGuid().ToString('N')
$fixtures = [Collections.Generic.List[object]]::new()
$events = [Collections.Generic.List[object]]::new()
$client = $null
$failure = $null
$tearingDown = $false
$subtreePassed = $false
$disconnectPassed = $false
$deadlinePassed = $false

function Record([string] $Check, [string] $Status, [hashtable] $Details = @{}) {
    $value = @{ check = $Check; status = $Status; milliseconds = $clock.ElapsedMilliseconds }
    foreach ($key in $Details.Keys) { $value[$key] = $Details[$key] }
    $events.Add($value)
    $value | ConvertTo-Json -Depth 6 -Compress | Write-Output
}

function Start-Docker([string[]] $Arguments, [switch] $FirstLine) {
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
    return @{
        process = $process
        stdout = if ($FirstLine) { $null } else { $process.StandardOutput.ReadToEndAsync() }
        first_line = if ($FirstLine) { $process.StandardOutput.ReadLineAsync() } else { $null }
        stderr = $process.StandardError.ReadToEndAsync()
    }
}

function Invoke-Docker([string[]] $Arguments, [int] $TimeoutMs = 3000) {
    $remaining = 25000 - $clock.ElapsedMilliseconds
    if (-not $tearingDown -and $remaining -lt 8000) { throw 'fixture_work_deadline' }
    if ($remaining -le 0) { throw 'fixture_total_deadline' }
    $limit = [Math]::Min($TimeoutMs, $remaining)
    $running = Start-Docker $Arguments
    try {
        $until = $clock.ElapsedMilliseconds + $limit
        while (-not $running.process.HasExited -and $clock.ElapsedMilliseconds -lt $until) {
            [void] $running.process.WaitForExit(100)
        }
        if (-not $running.process.HasExited) {
            $running.process.Kill()
            [void] $running.process.WaitForExit(500)
            throw 'docker_client_timeout_server_state_unknown'
        }
        if ($running.process.ExitCode -ne 0) { throw 'docker_command_failed' }
        $until = [Math]::Min(25000, $clock.ElapsedMilliseconds + 500)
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

function Assert-Owned([hashtable] $Fixture) {
    # Recover a possibly-created resource after a timed-out docker run. The
    # random name is only a lookup hint; matching ownership labels remain
    # mandatory before any stop/remove operation.
    if ($null -eq $Fixture.id) {
        $Fixture.id = Invoke-Docker @('inspect', '--format', '{{.Id}}', $Fixture.name)
    }
    if ($Fixture.id -cnotmatch '^[a-f0-9]{64}$') { throw 'invalid_owned_fixture_id' }
    $labels = Invoke-Docker @('inspect', '--format', '{{json .Config.Labels}}', $Fixture.id) |
        ConvertFrom-Json -AsHashtable
    if ($labels['swarm.phase0.fixture'] -cne $runId -or
            $labels['swarm.phase0.test'] -cne 'lifecycle' -or
            $labels['swarm.phase0.role'] -cne $Fixture.role) { throw 'fixture_ownership_mismatch' }
}

function Get-State([hashtable] $Fixture) {
    return (Invoke-Docker @('inspect', '--format',
        '{"running":{{.State.Running}},"pid":{{.State.Pid}},"exit_code":{{.State.ExitCode}}}',
        $Fixture.id) | ConvertFrom-Json -AsHashtable)
}

function New-Fixture([string] $Role, [string] $Code) {
    $name = "swarm-phase0-lifecycle-$Role-$runId"
    $fixture = @{ id = $null; name = $name; role = $Role; removed = $false }
    $fixtures.Add($fixture)
    $arguments = @('run', '--detach', '--name', $name,
        '--label', "swarm.phase0.fixture=$runId", '--label', 'swarm.phase0.test=lifecycle',
        '--label', "swarm.phase0.role=$Role", '--network', 'none', '--read-only',
        '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
        '--pids-limit', '32', '--memory', '96m', '--cpus', '0.5', '--init',
        '--env', 'PYTHONDONTWRITEBYTECODE=1', '--entrypoint', 'python3',
        'swarm-phase0:local', '-u', '-c', $Code)
    $id = Invoke-Docker $arguments 5000
    if ($id -cnotmatch '^[a-f0-9]{64}$') { throw 'invalid_created_fixture_id' }
    $fixture.id = $id
    Assert-Owned $fixture
    $mounts = @(Invoke-Docker @('inspect', '--format', '{{json .Mounts}}', $id) | ConvertFrom-Json)
    if ($mounts.Count -ne 0) { throw 'unexpected_fixture_mount' }
    Record 'lifecycle_fixture_created' 'PASS' @{ role = $Role; container_id = $id; mounts = 0 }
    return $fixture
}

function Stop-Owned([hashtable] $Fixture) {
    Assert-Owned $Fixture
    [void] (Invoke-Docker @('stop', '--time', '1', $Fixture.id) 3000)
    $state = Get-State $Fixture
    $terminal = -not $state.running -and $state.pid -eq 0
    Record 'lifecycle_container_terminal' $(if ($terminal) { 'PASS' } else { 'FAIL' }) @{
        role = $Fixture.role; running = [bool] $state.running
        namespace_init_pid = $state.pid; exit_code = $state.exit_code
        cleanup_scope = 'entire owned container, including detached processes'
    }
    if (-not $terminal) { throw 'fixture_not_terminal' }
}

$treeCode = @'
import json,os,subprocess,time
child_code = "import json,os,subprocess,time; g=subprocess.Popen(['sleep','60'],start_new_session=True); print(json.dumps({'child':os.getpid(),'grandchild':g.pid}),flush=True); time.sleep(60)"
c=subprocess.Popen(['python3','-u','-c',child_code])
print(json.dumps({'parent':os.getpid(),'child':c.pid}),flush=True)
time.sleep(60)
'@
$snapshotCode = @'
import json,os
out={}
for p in os.listdir('/proc'):
 if p.isdecimal():
  try:
   with open('/proc/'+p+'/stat') as f: a=f.read().rsplit(')',1)[1].split()
   out[p]={'ppid':int(a[1]),'pgid':int(a[2]),'sid':int(a[3])}
  except FileNotFoundError: pass
print(json.dumps(out))
'@

try {
    # Record emits JSON to stdout; suppress it while returning the fixture handle.
    $created = @(New-Fixture 'subtree' $treeCode)
    $tree = $created[-1]
    $until = $clock.ElapsedMilliseconds + 3000
    $parentPid = $childPid = $grandchildPid = $null
    do {
        $logs = Invoke-Docker @('logs', $tree.id)
        foreach ($line in ($logs -split '\r?\n')) {
            if ([string]::IsNullOrWhiteSpace($line)) { continue }
            $item = $line | ConvertFrom-Json -AsHashtable
            if ($item.ContainsKey('parent')) { $parentPid = [int] $item.parent }
            if ($item.ContainsKey('child')) { $childPid = [int] $item.child }
            if ($item.ContainsKey('grandchild')) { $grandchildPid = [int] $item.grandchild }
        }
        if ($null -eq $grandchildPid) { Start-Sleep -Milliseconds 100 }
    } while ($null -eq $grandchildPid -and $clock.ElapsedMilliseconds -lt $until)
    if ($null -eq $parentPid -or $null -eq $childPid -or $null -eq $grandchildPid) {
        throw 'fixture_tree_not_observed'
    }
    $snapshot = Invoke-Docker @('exec', $tree.id, 'python3', '-c', $snapshotCode) | ConvertFrom-Json -AsHashtable
    $treeExists = $snapshot.ContainsKey([string] $parentPid) -and
        $snapshot.ContainsKey([string] $childPid) -and $snapshot.ContainsKey([string] $grandchildPid)
    if (-not $treeExists) { throw 'fixture_tree_missing_process' }
    $detached = $snapshot[[string] $grandchildPid].sid -eq $grandchildPid -and
        $snapshot[[string] $grandchildPid].sid -ne $snapshot[[string] $parentPid].sid
    $parentage = $snapshot[[string] $childPid].ppid -eq $parentPid -and
        $snapshot[[string] $grandchildPid].ppid -eq $childPid
    Record 'lifecycle_detached_tree_observed' $(if ($detached -and $parentage) { 'PASS' } else { 'FAIL' }) @{
        parent_pid = $parentPid; child_pid = $childPid; detached_grandchild_pid = $grandchildPid
        parentage_verified = $parentage; detached_session_verified = $detached
    }
    if (-not $detached -or -not $parentage) { throw 'fixture_tree_shape_mismatch' }
    Stop-Owned $tree
    $subtreePassed = $true

    $created = @(New-Fixture 'disconnect' 'import time; time.sleep(60)')
    $disconnect = $created[-1]
    Assert-Owned $disconnect
    $execCode = 'import os,time; print(os.getpid(),flush=True); time.sleep(12)'
    # This client's server-side workload is bounded even if the controller dies.
    $client = Start-Docker @('exec', $disconnect.id, 'python3', '-u', '-c', $execCode) -FirstLine
    $until = [Math]::Min(17000, $clock.ElapsedMilliseconds + 2000)
    while (-not $client.first_line.IsCompleted -and $clock.ElapsedMilliseconds -lt $until) {
        Start-Sleep -Milliseconds 50
    }
    $serverPid = 0
    if (-not $client.first_line.IsCompletedSuccessfully -or
            -not [int]::TryParse($client.first_line.Result, [ref] $serverPid) -or $serverPid -le 0) {
        throw 'server_exec_start_not_observed'
    }
    $client.stdout = $client.process.StandardOutput.ReadToEndAsync()
    if ($client.process.HasExited) { throw 'exec_client_exited_before_termination_test' }
    $client.process.Kill()
    if (-not $client.process.WaitForExit(1000)) { throw 'exec_client_did_not_terminate' }
    $until = $clock.ElapsedMilliseconds + 500
    while (-not $client.stdout.IsCompleted -and $clock.ElapsedMilliseconds -lt $until) {
        Start-Sleep -Milliseconds 20
    }
    $state = Get-State $disconnect
    $snapshot = Invoke-Docker @('exec', $disconnect.id, 'python3', '-c', $snapshotCode) | ConvertFrom-Json -AsHashtable
    $serverAlive = $serverPid -gt 0 -and $snapshot.ContainsKey([string] $serverPid)
    $disconnectPassed = [bool] $state.running -and $state.pid -gt 0
    Record 'lifecycle_exec_client_disconnect' $(if ($disconnectPassed) { 'PASS' } else { 'FAIL' }) @{
        docker_client_terminated = $true; container_remained_running = [bool] $state.running
        server_exec_started_before_disconnect = $true
        exec_process_pid_observed = $serverPid -gt 0; exec_process_still_present = $serverAlive
        client_termination_proves_server_cancellation = $false
    }
    if (-not $disconnectPassed) { throw 'fixture_container_not_running_after_client_exit' }
    Stop-Owned $disconnect

    $created = @(New-Fixture 'deadline' 'import time; time.sleep(60)')
    $deadlineFixture = $created[-1]
    $deadlineStarted = $clock.ElapsedMilliseconds
    $deadlineAt = $deadlineStarted + 1000
    while ($clock.ElapsedMilliseconds -lt $deadlineAt) { Start-Sleep -Milliseconds 50 }
    Stop-Owned $deadlineFixture
    $deadlineElapsed = $clock.ElapsedMilliseconds - $deadlineStarted
    $deadlinePassed = $deadlineElapsed -ge 1000 -and $deadlineElapsed -lt 4000
    Record 'lifecycle_supervisor_deadline' $(if ($deadlinePassed) { 'PASS' } else { 'FAIL' }) @{
        job_deadline_ms = 1000; observed_stop_after_ms = $deadlineElapsed
        enforcement_scope = 'host supervisor stops whole owned container'
    }
    if (-not $deadlinePassed) { throw 'fixture_deadline_not_bounded' }
} catch {
    $failure = $_.Exception.GetType().Name
    Record 'lifecycle_fixture_error' 'FAIL' @{ exception_type = $failure }
} finally {
    $tearingDown = $true
    if ($null -ne $client) {
        try {
            if (-not $client.process.HasExited) {
                $client.process.Kill()
                [void] $client.process.WaitForExit(500)
            }
        } catch { $failure = 'ClientCleanupFailure' }
        $client.process.Dispose()
    }
    foreach ($fixture in $fixtures) {
        try {
            Assert-Owned $fixture
            $state = Get-State $fixture
            if ($state.running) { Stop-Owned $fixture }
            Assert-Owned $fixture
            [void] (Invoke-Docker @('rm', $fixture.id) 2000)
            $fixture.removed = $true
            Record 'lifecycle_owned_fixture_removed' 'PASS' @{ role = $fixture.role; container_id = $fixture.id }
        } catch {
            $failure = 'FixtureCleanupUnverified'
            Record 'lifecycle_owned_fixture_removed' 'FAIL' @{
                role = $fixture.role; container_id = $fixture.id; ownership_required_before_mutation = $true
                fixture_name = $fixture.name
            }
        }
    }
}

$passed = $subtreePassed -and $disconnectPassed -and $deadlinePassed -and $null -eq $failure -and
    $fixtures.Count -eq 3 -and @($fixtures | Where-Object { -not $_.removed }).Count -eq 0
$summary = @{
    check = 'credential_free_lifecycle'; status = if ($passed) { 'PASS' } else { 'FAIL' }
    fixture_owner_label = $runId
    duration_ms = $clock.ElapsedMilliseconds; budget_ms = 25000
    subtree_cleanup_verified = $subtreePassed; client_disconnect_distinguished = $disconnectPassed
    whole_container_deadline_verified = $deadlinePassed
    exception_type = $failure; provider_calls = 0; credentials_mounted = $false
    existing_containers_modified = $false
    namespace_cleanup_evidence = 'owned container stopped, Running=false and init PID=0; all its processes share the container lifecycle'
}
try {
    $path = Join-Path $PSScriptRoot 'results/lifecycle.json'
    [void] (New-Item -ItemType Directory -Path (Split-Path -Parent $path) -Force)
    @{ summary = $summary; events = @($events.ToArray()) } |
        ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $path -Encoding utf8
} catch {
    $passed = $false
    $summary.status = 'FAIL'
    $summary.artifact_write_failed = $true
}
$summary | ConvertTo-Json -Depth 6 -Compress | Write-Output
if ($passed) { exit 0 } else { exit 2 }
