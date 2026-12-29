import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from pydantic import ValidationError

from factory.guards import GuardLog
from factory.schemas.target_profile import NetworkPolicy
from factory.tools import fetch, net_sandbox, shell
from factory.tools.net_sandbox import (
    AllowlistConnectProxy,
    SandboxUnavailableError,
    build_sandbox_command,
    host_allowed_by_policy,
    merge_network_policy,
    require_net_sandbox,
    reset_sandbox_state,
    run_sandboxed,
    set_guard_log,
    set_network_policy,
)


@pytest.fixture(autouse=True)
def _clean_sandbox():
    reset_sandbox_state()
    yield
    reset_sandbox_state()


# --- NetworkPolicy schema validation ---------------------------------------


def test_network_policy_validation_and_normalization():
    p = NetworkPolicy.model_validate({
        "allowed_hosts": ["  API.GitHub.com ", "*.Example.org", "api.github.com"],
        "denied_hosts": ["Bad.Example.org", "bad.example.org"],
    })
    assert p.allowed_hosts == ["api.github.com", "*.example.org"]
    assert p.denied_hosts == ["bad.example.org"]


@pytest.mark.parametrize("bad", [
    ["*"],
    ["*.com"],
    ["https://example.com"],
    ["example.com:443"],
    ["example.com/path"],
    [""],
    ["   "],
    ["127.0.0.1"],
    ["10.0.0.1"],
    ["93.184.216.34"],
    ["::1"],
])
def test_network_policy_rejects_invalid_entries(bad):
    with pytest.raises(ValidationError):
        NetworkPolicy.model_validate({"allowed_hosts": bad})
    with pytest.raises(ValidationError):
        NetworkPolicy.model_validate({"denied_hosts": bad})


# --- merge_network_policy & host_allowed_by_policy -------------------------


def test_merge_network_policy_additive_rules():
    factory_pol = NetworkPolicy(
        allowed_hosts=["*.github.com", "pypi.org"],
        denied_hosts=["gist.github.com"],
    )
    target_pol = NetworkPolicy(
        allowed_hosts=["api.github.com", "evil.example.com"],
        denied_hosts=["raw.github.com"],
    )
    merged = merge_network_policy(factory_pol, target_pol)
    # Factory denials are never dropped; target denials are added
    assert merged.denied_hosts == ["gist.github.com", "raw.github.com"]
    # Factory allowlist narrows target allowlist
    assert merged.allowed_hosts == ["api.github.com"]

    assert host_allowed_by_policy("api.github.com", merged) is True
    assert host_allowed_by_policy("gist.github.com", merged) is False
    assert host_allowed_by_policy("raw.github.com", merged) is False
    assert host_allowed_by_policy("evil.example.com", merged) is False
    assert host_allowed_by_policy("pypi.org", merged) is False


def test_merge_network_policy_empty_factory_allowlist_uses_target():
    factory_pol = NetworkPolicy(allowed_hosts=[], denied_hosts=["blocked.example.com"])
    target_pol = NetworkPolicy(allowed_hosts=["blocked.example.com", "ok.example.com"], denied_hosts=[])
    merged = merge_network_policy(factory_pol, target_pol)
    assert merged.allowed_hosts == ["blocked.example.com", "ok.example.com"]
    assert merged.denied_hosts == ["blocked.example.com"]
    # denied_hosts always wins over allowed_hosts
    assert host_allowed_by_policy("blocked.example.com", merged) is False
    assert host_allowed_by_policy("ok.example.com", merged) is True


def test_host_allowed_by_policy_edge_cases():
    pol = NetworkPolicy(allowed_hosts=["*.example.org", "api.test"], denied_hosts=["secret.example.org"])
    assert host_allowed_by_policy("", pol) is False
    assert host_allowed_by_policy("   ", pol) is False
    assert host_allowed_by_policy("127.0.0.1", pol) is False
    assert host_allowed_by_policy("::1", pol) is False
    assert host_allowed_by_policy("example.org", pol) is False  # wildcard needs subdomain
    assert host_allowed_by_policy("sub.example.org", pol) is True
    assert host_allowed_by_policy("SUB.EXAMPLE.ORG", pol) is True
    assert host_allowed_by_policy("secret.example.org", pol) is False
    assert host_allowed_by_policy("api.test", NetworkPolicy()) is False  # default deny-all


# --- Fail-closed behavior & backend construction ---------------------------


def test_fail_closed_when_sandbox_unavailable(ws, monkeypatch, set_prof):
    monkeypatch.delenv("FACTORY_NETNS", raising=False)
    monkeypatch.setenv("FACTORY_REQUIRE_NET_SANDBOX", "1")
    assert require_net_sandbox() is True
    # Force no backend even if running on a Linux host that permits unshare
    monkeypatch.setattr(net_sandbox.sys, "platform", "darwin")

    log = GuardLog()
    set_guard_log(log)
    set_prof(toolchain={"checks": [{"name": "ok", "run": "true"}]})
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    (ws / "f.txt").write_text("x")

    out_shell = shell.shell_in_workspace("echo hi")
    out_checks = shell.run_checks()
    out_commit = shell.git_commit("Add f")

    assert out_shell.startswith("error: blocked net_sandbox:")
    assert out_checks.startswith("error: blocked net_sandbox:")
    assert out_commit.startswith("error: blocked net_sandbox:")
    net_events = [e for e in log.events if e["guard"] == "net_sandbox"]
    assert len(net_events) == 3
    assert all(e["rule"] == "sandbox_unavailable" for e in net_events)


def test_build_sandbox_command_netns_with_and_without_proxy(monkeypatch):
    monkeypatch.setenv("FACTORY_NETNS", "sf-test-ns")
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini")
    monkeypatch.setattr(shutil, "which", lambda b: f"/usr/bin/{b}" if b in ("sudo", "ip", "setpriv") else None)

    probe_calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        probe_calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    # Empty allowed_hosts -> no proxy, minimal outer_env, env -i for child
    set_network_policy(NetworkPolicy())
    cmd, outer_env, cleanup = build_sandbox_command(["echo", "hi"], {"CI": "true", "PATH": "/usr/bin"})
    try:
        assert len(probe_calls) == 1
        assert cmd[:6] == ["sudo", "-n", "ip", "netns", "exec", "sf-test-ns"]
        assert "setpriv" in cmd and "--clear-groups" in cmd
        assert "env" in cmd and "-i" in cmd
        assert "CI=true" in cmd and "PATH=/usr/bin" in cmd
        assert cmd[-2:] == ["echo", "hi"]
        assert set(outer_env.keys()) == {"PATH"}
        assert "GEMINI_API_KEY" not in outer_env
    finally:
        cleanup()

    # Probe result is cached per (ns, uid)
    set_network_policy(NetworkPolicy(allowed_hosts=["pypi.org"]))
    cmd2, outer_env2, cleanup2 = build_sandbox_command(["echo", "hi"], {"CI": "true"})
    assert len(probe_calls) == 1
    sock_path = Path(cmd2[cmd2.index("-c") + 2])
    try:
        assert sys.executable in cmd2
        assert sock_path.exists()
        assert (sock_path.stat().st_mode & 0o777) == 0o600
        assert set(outer_env2.keys()) == {"PATH"}
    finally:
        cleanup2()
    assert not sock_path.exists()
    assert not sock_path.parent.exists()


def test_build_sandbox_command_unshare_linux(monkeypatch):
    monkeypatch.delenv("FACTORY_NETNS", raising=False)
    monkeypatch.setattr(net_sandbox.sys, "platform", "linux")
    monkeypatch.setattr(shutil, "which", lambda b: "/usr/bin/unshare" if b == "unshare" else None)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
    )
    cmd, env, cleanup = build_sandbox_command(["echo", "ok"], {"CI": "true"})
    try:
        assert cmd[:4] == ["unshare", "-rn", "--", "sh"]
        assert cmd[-2:] == ["echo", "ok"]
        assert env == {"CI": "true"}
    finally:
        cleanup()


def test_run_sandboxed_always_runs_cleanup_on_timeout(tmp_path, monkeypatch):
    cleaned = []
    monkeypatch.setattr(
        net_sandbox,
        "build_sandbox_command",
        lambda args, env: (args, env, lambda: cleaned.append(True)),
    )

    def raise_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="x", timeout=1)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        run_sandboxed(["sleep", "5"], cwd=tmp_path, env={}, timeout=1)
    assert cleaned == [True]


# --- AllowlistConnectProxy TCP tests ---------------------------------------


def _start_echo_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def _serve():
        while not stop.is_set():
            srv.settimeout(0.1)
            try:
                c, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with c:
                data = c.recv(4096)
                if data:
                    c.sendall(b"ECHO:" + data)

    t = threading.Thread(target=_serve, daemon=True)
    t.start()

    def _close():
        stop.set()
        srv.close()
        t.join(timeout=1.0)

    return port, _close


def _send_proxy_request(proxy_port: int, request_bytes: bytes, payload: bytes | None = None) -> bytes:
    with socket.create_connection(("127.0.0.1", proxy_port), timeout=5.0) as s:
        s.sendall(request_bytes)
        resp = bytearray()
        while b"\r\n\r\n" not in resp:
            chunk = s.recv(4096)
            if not chunk:
                break
            resp += chunk
        if payload and b"200 Connection Established" in resp:
            s.sendall(payload)
            s.shutdown(socket.SHUT_WR)
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                resp += chunk
        return bytes(resp)


def test_allowlist_connect_proxy_policy_and_pinning(monkeypatch):
    echo_port, stop_echo = _start_echo_server()
    log = GuardLog()
    pol = NetworkPolicy(
        allowed_hosts=["allowed.example", "*.sub.example"],
        denied_hosts=["blocked.sub.example"],
    )
    lookups: dict[str, int] = {}

    def stub_resolve(host: str) -> list[str]:
        lookups[host] = lookups.get(host, 0) + 1
        if host == "allowed.example":
            # Lookup 2+ would return private non-loopback IP if proxy ever re-resolved
            return ["127.0.0.1"] if lookups[host] == 1 else ["10.0.0.1"]
        if host == "private.sub.example":
            return ["169.254.169.254"]
        return ["127.0.0.1"]

    monkeypatch.setattr(fetch, "_resolve", stub_resolve)

    orig_create_conn = socket.create_connection
    dialed_targets: list[tuple[object, int]] = []

    def spy_create_connection(address, *args, **kwargs):
        dialed_targets.append(address)
        return orig_create_conn(address, *args, **kwargs)

    monkeypatch.setattr(net_sandbox.socket, "create_connection", spy_create_connection)

    try:
        with AllowlistConnectProxy(pol, allow_loopback=True, guard_log=log) as proxy:
            assert proxy.port is not None

            # Allowed host tunnels bytes through pinned IP
            res = _send_proxy_request(
                proxy.port,
                f"CONNECT allowed.example:{echo_port} HTTP/1.1\r\nHost: allowed.example:{echo_port}\r\n\r\n".encode(),
                payload=b"hello-proxy",
            )
            assert res.startswith(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            assert res.endswith(b"ECHO:hello-proxy")
            assert lookups["allowed.example"] == 1
            assert ("127.0.0.1", echo_port) in dialed_targets
            assert all(addr[0] != "allowed.example" for addr in dialed_targets)

            # Denied host takes precedence over wildcard allowlist
            res_denied = _send_proxy_request(
                proxy.port,
                f"CONNECT blocked.sub.example:{echo_port} HTTP/1.1\r\n\r\n".encode(),
            )
            assert res_denied.startswith(b"HTTP/1.1 403 Forbidden")

            # Off-allowlist host blocked
            res_other = _send_proxy_request(
                proxy.port,
                f"CONNECT evil.example:{echo_port} HTTP/1.1\r\n\r\n".encode(),
            )
            assert res_other.startswith(b"HTTP/1.1 403 Forbidden")

            # Private IP blocked even when hostname matches allowlist
            res_priv = _send_proxy_request(
                proxy.port,
                f"CONNECT private.sub.example:{echo_port} HTTP/1.1\r\n\r\n".encode(),
            )
            assert res_priv.startswith(b"HTTP/1.1 403 Forbidden")

            # Non-CONNECT HTTP request rejected with 403
            res_get = _send_proxy_request(
                proxy.port,
                b"GET http://allowed.example/ HTTP/1.1\r\nHost: allowed.example\r\n\r\n",
            )
            assert res_get.startswith(b"HTTP/1.1 403 Forbidden")

            # IP literal target rejected
            res_ip = _send_proxy_request(
                proxy.port,
                f"CONNECT 127.0.0.1:{echo_port} HTTP/1.1\r\n\r\n".encode(),
            )
            assert res_ip.startswith(b"HTTP/1.1 403 Forbidden")

        assert any(e["guard"] == "net_sandbox" and e["rule"] == "denied_host" for e in log.events)
        assert any(e["guard"] == "net_sandbox" and e["rule"] == "private_address" for e in log.events)
    finally:
        stop_echo()


def test_allowlist_connect_proxy_enforces_port_443_and_loopback_block(monkeypatch):
    log = GuardLog()
    pol = NetworkPolicy(allowed_hosts=["allowed.example"])
    monkeypatch.setattr(fetch, "_resolve", lambda h: ["127.0.0.1"])

    with AllowlistConnectProxy(pol, allow_loopback=False, guard_log=log) as proxy:
        assert proxy.port is not None
        # Non-443 port rejected when allow_loopback=False
        res_port = _send_proxy_request(proxy.port, b"CONNECT allowed.example:80 HTTP/1.1\r\n\r\n")
        assert res_port.startswith(b"HTTP/1.1 403 Forbidden")

        # Port 443 resolving to 127.0.0.1 rejected when allow_loopback=False
        res_lo = _send_proxy_request(proxy.port, b"CONNECT allowed.example:443 HTTP/1.1\r\n\r\n")
        assert res_lo.startswith(b"HTTP/1.1 403 Forbidden")
        assert any(e["rule"] == "private_address" for e in log.events)


# --- Live ip netns integration test (CI Linux only) -------------------------


@pytest.mark.skipif(not os.environ.get("FACTORY_NETNS"), reason="FACTORY_NETNS not configured")
def test_live_netns_isolation_and_ownership(ws, monkeypatch):
    monkeypatch.setenv("FACTORY_REQUIRE_NET_SANDBOX", "1")
    set_network_policy(NetworkPolicy())

    # External TCP to 1.1.1.1:443 must fail inside the loopback-only netns
    ext = shell.shell_in_workspace(
        "python3 -c \"import socket; s=socket.create_connection(('1.1.1.1', 443), timeout=2)\""
    )
    assert "exit_code=0" not in ext

    # Localhost 127.0.0.1 server + client inside the netns must succeed
    local = shell.shell_in_workspace(
        "python3 -c \""
        "import http.server, threading, urllib.request; "
        "srv = http.server.HTTPServer(('127.0.0.1', 0), "
        "type('H', (http.server.BaseHTTPRequestHandler,), "
        "{'do_GET': lambda self: (self.send_response(200), self.end_headers(), self.wfile.write(b'ok')), "
        "'log_message': lambda *a: None})); "
        "threading.Thread(target=srv.handle_request, daemon=True).start(); "
        "print(urllib.request.urlopen(f'http://127.0.0.1:{srv.server_address[1]}/').read().decode())\""
    )
    assert "exit_code=0" in local and "ok" in local

    # git_commit inside netns preserves non-root UID ownership
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    (ws / "hello.txt").write_text("world")
    res = shell.git_commit("Test netns commit")
    assert res.startswith("committed")
    assert (ws / ".git" / "HEAD").stat().st_uid == os.getuid()
