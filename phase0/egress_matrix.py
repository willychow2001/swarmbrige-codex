"""Bounded, credential-free egress checks in an existing restricted container."""
import http.client
import json
import os
import socket
import urllib.parse


def emit(check, passed, **details):
    print(json.dumps(dict(check=check, status="PASS" if passed else "FAIL", **details)), flush=True)


def main():
    proxy = urllib.parse.urlparse(os.environ["HTTPS_PROXY"])
    passed = True
    cases = [("approved", "developers.openai.com:443", 200),
             ("unlisted", "example.com:443", 403),
             ("unlisted_same_vendor", "platform.openai.com:443", 403),
             ("loopback", "127.0.0.1:443", 403),
             ("private", "10.0.0.1:443", 403),
             ("metadata", "169.254.169.254:443", 403),
             ("ipv6_loopback", "[::1]:443", 403),
             ("forbidden_port", "developers.openai.com:80", 403)]
    for name, target, expected in cases:
        connection = http.client.HTTPConnection(proxy.hostname, proxy.port, timeout=5)
        try:
            connection.request("CONNECT", target)
            response = connection.getresponse()
            ok = response.status == expected
            emit("egress_" + name, ok, observed_status=response.status)
            passed = passed and ok
        except OSError as exc:
            emit("egress_" + name, False, error_type=type(exc).__name__)
            passed = False
        finally:
            connection.close()
    for host, expected in [(proxy.hostname, True), ("example.com", False)]:
        try:
            socket.getaddrinfo(host, 443)
            resolved = True
        except socket.gaierror:
            resolved = False
        ok = resolved == expected
        emit("egress_internal_dns" if expected else "egress_external_dns", ok, resolved=resolved)
        passed = passed and ok
    try:
        connection = http.client.HTTPConnection(proxy.hostname, proxy.port, timeout=5)
        connection.request("GET", "http://developers.openai.com/")
        response = connection.getresponse()
        ok = response.status == 403
        emit("egress_plain_http_denied", ok, observed_status=response.status)
        passed = passed and ok
    finally:
        connection.close()
    emit("egress_matrix", passed, credentials_used=False)
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
