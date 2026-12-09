$ErrorActionPreference = 'Stop'
# The listener exists only while this probe runs, on an OS-selected loopback port.
$listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
$listener.Start()
try {
    $probePort = $listener.LocalEndpoint.Port
    $hostTarget = docker compose -f phase0/compose.yaml exec -T proxy python3 -c "import socket; print(socket.gethostbyname('host.docker.internal'))"
    if ($LASTEXITCODE -ne 0) { throw 'Host alias could not be resolved from the outbound control container; probe is inconclusive.' }
    $hostTarget = $hostTarget.Trim()
    $probeCode = @'
import errno, json, os, socket
port = int(os.environ['PHASE0_HOST_PORT'])
control = os.environ['PHASE0_PROBE_ROLE'] == 'control'
try:
    with socket.create_connection((os.environ['PHASE0_HOST_TARGET'], port), timeout=4):
        pass
    print(json.dumps({'check':'controlled_host_listener', 'role':os.environ['PHASE0_PROBE_ROLE'], 'status':'PASS' if control else 'FAIL', 'reason':'Connected'}))
    raise SystemExit(0 if control else 1)
except OSError as exc:
    blocked = not control and exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH)
    print(json.dumps({'check':'controlled_host_listener', 'role':os.environ['PHASE0_PROBE_ROLE'], 'status':'PASS' if blocked else 'INCONCLUSIVE', 'outcome':type(exc).__name__, 'note':'Only this controlled endpoint was tested'}))
    raise SystemExit(0 if blocked else 2)
'@
    $probeCode | docker compose -f phase0/compose.yaml exec -T -e "PHASE0_HOST_PORT=$probePort" -e "PHASE0_HOST_TARGET=$hostTarget" -e PHASE0_PROBE_ROLE=control proxy python3 -
    if ($LASTEXITCODE -ne 0) { throw 'Positive control could not reach the listener; cannot claim host isolation.' }
    $probeCode | docker compose -f phase0/compose.yaml exec -T -e "PHASE0_HOST_PORT=$probePort" -e "PHASE0_HOST_TARGET=$hostTarget" -e PHASE0_PROBE_ROLE=worker worker python3 -
    $probeExit = $LASTEXITCODE
} finally {
    $listener.Stop()
}
exit $probeExit
