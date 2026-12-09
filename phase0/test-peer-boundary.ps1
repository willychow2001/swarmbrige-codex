$ErrorActionPreference = 'Stop'
$fixtureName = 'swarm-phase0-peer-' + [Guid]::NewGuid().ToString('N').Substring(0, 12)
$fixtureId = docker run -d --name $fixtureName --label swarm.phase=0 --network swarm-phase0_gemini_restricted --read-only --cap-drop ALL --security-opt no-new-privileges:true swarm-phase0:local python3 -m http.server 8765 --directory /opt/phase0
if ($LASTEXITCODE -ne 0 -or $fixtureId -notmatch '^[a-f0-9]{64}$') { throw 'Could not start owned peer fixture.' }
try {
    $peerIp = docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' $fixtureId
    if ($LASTEXITCODE -ne 0) { throw 'Could not inspect peer fixture.' }
    $probeCode = @'
import errno, json, os, socket, time
control = os.environ['PHASE0_PROBE_ROLE'] == 'control'
for attempt in range(5):
    try:
        with socket.create_connection((os.environ['PHASE0_PEER_IP'], 8765), timeout=2):
            pass
        print(json.dumps({'check':'controlled_peer_listener', 'role':os.environ['PHASE0_PROBE_ROLE'], 'status':'PASS' if control else 'FAIL', 'reason':'Connected'}))
        raise SystemExit(0 if control else 1)
    except OSError as exc:
        if control and attempt < 4:
            time.sleep(0.2)
            continue
        blocked = not control and exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH)
        print(json.dumps({'check':'controlled_peer_listener', 'role':os.environ['PHASE0_PROBE_ROLE'], 'status':'PASS' if blocked else 'INCONCLUSIVE', 'outcome':type(exc).__name__}))
        raise SystemExit(0 if blocked else 2)
'@
    $probeCode | docker compose -f phase0/compose.yaml exec -T -e "PHASE0_PEER_IP=$peerIp" -e PHASE0_PROBE_ROLE=control gemini-proxy python3 -
    if ($LASTEXITCODE -ne 0) { throw 'Positive peer control failed.' }
    $probeCode | docker compose -f phase0/compose.yaml exec -T -e "PHASE0_PEER_IP=$peerIp" -e PHASE0_PROBE_ROLE=worker worker python3 -
    $probeExit = $LASTEXITCODE
} finally {
    docker rm -f $fixtureId | Out-Null
}
exit $probeExit
