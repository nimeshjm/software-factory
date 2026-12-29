"""Network egress sandboxing for subprocess tools (shell_in_workspace, run_checks, git_commit).

Isolates agent subprocesses inside a loopback-only Linux network namespace (``FACTORY_NETNS`` via
``sudo -n ip netns exec <ns> setpriv ...`` or ``unshare -rn`` when permitted). When effective
``network_policy.allowed_hosts`` is non-empty under ``FACTORY_NETNS``, outbound HTTPS is routed
through a host-side ``AllowlistConnectProxy`` enforcing policy and pinned-IP dialing.
"""

from __future__ import annotations

import ipaddress
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from factory.schemas.target_profile import NetworkPolicy

if TYPE_CHECKING:
    from factory.guards.events import GuardLog


class SandboxUnavailableError(RuntimeError):
    """Raised when FACTORY_REQUIRE_NET_SANDBOX is enabled and no sandbox backend is usable."""


_NETWORK_POLICY: NetworkPolicy | None = None
_GUARD_LOG: GuardLog | None = None
_NETNS_PROBE_CACHE: dict[tuple[str, int, int], tuple[bool, str]] = {}
_UNSHARE_PROBE_CACHE: tuple[bool, str] | None = None

_NETNS_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_CONNECT_HEADER_LIMIT = 16_384
_CONNECT_TIMEOUT_S = 10.0
_RELAY_CHUNK = 65_536

_BRIDGE_SCRIPT = """
import os, socket, subprocess, sys, threading

sock_path = sys.argv[1]
cmd = sys.argv[2:]

def _pump(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                try:
                    dst.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                break
            dst.sendall(data)
    except OSError:
        try:
            dst.close()
        except OSError:
            pass

def _handle(conn):
    try:
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        up.connect(sock_path)
    except OSError:
        conn.close()
        return
    t1 = threading.Thread(target=_pump, args=(conn, up), daemon=True)
    t2 = threading.Thread(target=_pump, args=(up, conn), daemon=True)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    for s in (conn, up):
        try:
            s.close()
        except OSError:
            pass

srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", 0))
srv.listen(64)
port = srv.getsockname()[1]

def _accept_loop():
    while True:
        try:
            c, _ = srv.accept()
        except OSError:
            break
        threading.Thread(target=_handle, args=(c,), daemon=True).start()

threading.Thread(target=_accept_loop, daemon=True).start()
env = os.environ.copy()
proxy_url = f"http://127.0.0.1:{port}"
env["HTTP_PROXY"] = proxy_url
env["HTTPS_PROXY"] = proxy_url
env["http_proxy"] = proxy_url
env["https_proxy"] = proxy_url
env["NO_PROXY"] = "localhost,127.0.0.1,::1"
env["no_proxy"] = "localhost,127.0.0.1,::1"
try:
    proc = subprocess.run(cmd, env=env)
    rc = proc.returncode
finally:
    try:
        srv.close()
    except OSError:
        pass
sys.exit(rc)
""".strip()


def merge_network_policy(factory_policy: NetworkPolicy, target_policy: NetworkPolicy) -> NetworkPolicy:
    """Combine factory-wide and target-profile network policies additively.

    ``denied_hosts`` is the sorted union (target can never remove factory denials).
    ``allowed_hosts`` uses target's list when factory's is empty, otherwise keeps only
    target entries matched by ``factory_policy.allowed_hosts``.
    """
    from factory.guards.tool_guard import _host_matches

    denied = sorted(set(factory_policy.denied_hosts) | set(target_policy.denied_hosts))
    if not factory_policy.allowed_hosts:
        allowed = list(target_policy.allowed_hosts)
    else:
        allowed = [h for h in target_policy.allowed_hosts if _host_matches(h, list(factory_policy.allowed_hosts))]
    return NetworkPolicy(allowed_hosts=allowed, denied_hosts=denied)


def host_allowed_by_policy(host: str, policy: NetworkPolicy) -> bool:
    """Return True iff ``host`` is a non-IP hostname permitted by ``policy`` (deny wins, default deny-all)."""
    from factory.guards.tool_guard import _host_matches

    h = (host or "").strip().lower()
    if not h:
        return False
    try:
        ipaddress.ip_address(h.split("%", 1)[0])
    except ValueError:
        pass
    else:
        return False
    if _host_matches(h, list(policy.denied_hosts)):
        return False
    if not policy.allowed_hosts:
        return False
    return _host_matches(h, list(policy.allowed_hosts))


def set_network_policy(policy: NetworkPolicy | None) -> None:
    """Install the effective process-wide NetworkPolicy."""
    global _NETWORK_POLICY
    _NETWORK_POLICY = policy


def get_network_policy() -> NetworkPolicy:
    """Return the effective NetworkPolicy, defaulting to deny-all."""
    return _NETWORK_POLICY if _NETWORK_POLICY is not None else NetworkPolicy()


def set_guard_log(log: GuardLog | None) -> None:
    """Install the GuardLog used to record net_sandbox events."""
    global _GUARD_LOG
    _GUARD_LOG = log


def reset_sandbox_state() -> None:
    """Clear process-wide policy, guard log, and cached backend probes."""
    global _NETWORK_POLICY, _GUARD_LOG, _UNSHARE_PROBE_CACHE
    _NETWORK_POLICY = None
    _GUARD_LOG = None
    _NETNS_PROBE_CACHE.clear()
    _UNSHARE_PROBE_CACHE = None


def require_net_sandbox() -> bool:
    """Return True when FACTORY_REQUIRE_NET_SANDBOX demands fail-closed isolation."""
    return os.environ.get("FACTORY_REQUIRE_NET_SANDBOX", "").strip().lower() in ("1", "true", "yes")


def _noop_cleanup() -> None:
    return None


def _parse_connect_target(target: str) -> tuple[str, int] | None:
    if not target:
        return None
    if target.startswith("["):
        end = target.find("]")
        if end == -1 or end + 1 >= len(target) or target[end + 1] != ":":
            return None
        host = target[1:end]
        port_str = target[end + 2:]
    else:
        if ":" not in target:
            return None
        host, port_str = target.rsplit(":", 1)
    if not host or any(c.isspace() for c in host) or not port_str.isdigit():
        return None
    port = int(port_str)
    if not 1 <= port <= 65535:
        return None
    return host, port


class AllowlistConnectProxy:
    """Pure-stdlib threaded HTTP CONNECT proxy enforcing NetworkPolicy and pinned-IP dialing."""

    def __init__(
        self,
        policy: NetworkPolicy,
        *,
        unix_path: str | Path | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
        allow_loopback: bool = False,
        guard_log: GuardLog | None = None,
    ) -> None:
        self.policy = policy
        self.unix_path = Path(unix_path) if unix_path is not None else None
        self.host = host
        self.requested_port = port
        self.allow_loopback = allow_loopback
        self.guard_log = guard_log
        self.address: tuple[str, int] | None = None
        self._sock: socket.socket | None = None
        self._stop_event = threading.Event()
        self._accept_thread: threading.Thread | None = None

    @property
    def port(self) -> int | None:
        return self.address[1] if self.address is not None else None

    @property
    def proxy_url(self) -> str | None:
        if self.address is None:
            return None
        return f"http://{self.address[0]}:{self.address[1]}"

    def start(self) -> AllowlistConnectProxy:
        """Bind the listening socket and start the accept loop thread."""
        if self._sock is not None:
            return self
        self._stop_event.clear()
        if self.unix_path is not None:
            self.unix_path.unlink(missing_ok=True)
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.bind(str(self.unix_path))
            os.chmod(self.unix_path, 0o600)
        else:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self.host, self.requested_port))
            self.address = sock.getsockname()
        sock.listen(64)
        sock.settimeout(0.2)
        self._sock = sock
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()
        return self

    def stop(self) -> None:
        """Stop the accept loop, close the listening socket, and unlink any Unix socket."""
        self._stop_event.set()
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2.0)
            self._accept_thread = None
        if self.unix_path is not None:
            self.unix_path.unlink(missing_ok=True)

    close = stop

    def __enter__(self) -> AllowlistConnectProxy:
        return self.start()

    def __exit__(self, *args: object) -> None:
        self.stop()

    def _record(self, rule: str, detail: str) -> None:
        if self.guard_log is not None:
            self.guard_log.record("net_sandbox", rule, detail)

    @staticmethod
    def _send_error(conn: socket.socket, status: str) -> None:
        try:
            conn.sendall(f"HTTP/1.1 {status}\r\nConnection: close\r\n\r\n".encode("ascii"))
        except OSError:
            pass

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set() and self._sock is not None:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

    def _handle_client(self, conn: socket.socket) -> None:
        from factory.tools import fetch

        upstream: socket.socket | None = None
        try:
            conn.settimeout(_CONNECT_TIMEOUT_S)
            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                if len(buf) >= _CONNECT_HEADER_LIMIT:
                    self._send_error(conn, "400 Bad Request")
                    return
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            head_bytes, _, rest = bytes(buf).partition(b"\r\n\r\n")
            first_line = head_bytes.decode("latin-1").split("\r\n", 1)[0].strip()
            parts = first_line.split()
            if len(parts) != 3 or not parts[2].upper().startswith("HTTP/"):
                self._send_error(conn, "400 Bad Request")
                return
            method, target, _ = parts
            if method.upper() != "CONNECT":
                self._record("denied_method", f"blocked non-CONNECT method {method}")
                self._send_error(conn, "403 Forbidden")
                return
            parsed = _parse_connect_target(target)
            if parsed is None:
                self._send_error(conn, "400 Bad Request")
                return
            req_host, port = parsed
            if port != 443 and not self.allow_loopback:
                self._record("denied_port", f"blocked port {port} for {req_host}")
                self._send_error(conn, "403 Forbidden")
                return
            if not host_allowed_by_policy(req_host, self.policy):
                self._record("denied_host", f"blocked host: {req_host}")
                self._send_error(conn, "403 Forbidden")
                return
            try:
                addrs = fetch._resolve(req_host)
            except OSError as exc:
                self._record("dns_error", f"could not resolve {req_host}: {exc}")
                self._send_error(conn, "502 Bad Gateway")
                return
            if not addrs:
                self._record("dns_error", f"could not resolve {req_host}")
                self._send_error(conn, "502 Bad Gateway")
                return
            for addr in addrs:
                is_lo = self.allow_loopback and fetch._is_loopback(addr)
                if fetch._bad_address(addr) and not is_lo:
                    self._record("private_address", f"{req_host} resolves to {addr}")
                    self._send_error(conn, "403 Forbidden")
                    return
            for pinned_ip in addrs:
                try:
                    upstream = socket.create_connection((pinned_ip, port), timeout=_CONNECT_TIMEOUT_S)
                    break
                except OSError:
                    upstream = None
            if upstream is None:
                self._send_error(conn, "502 Bad Gateway")
                return
            conn.settimeout(None)
            upstream.settimeout(None)
            conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if rest:
                upstream.sendall(rest)
            self._relay(conn, upstream)
        except OSError:
            pass
        finally:
            for s in (upstream, conn):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    @staticmethod
    def _relay(a: socket.socket, b: socket.socket) -> None:
        def _pump(src: socket.socket, dst: socket.socket) -> None:
            try:
                while True:
                    data = src.recv(_RELAY_CHUNK)
                    if not data:
                        try:
                            dst.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass
                        break
                    dst.sendall(data)
            except OSError:
                for s in (src, dst):
                    try:
                        s.close()
                    except OSError:
                        pass

        t1 = threading.Thread(target=_pump, args=(a, b), daemon=True)
        t2 = threading.Thread(target=_pump, args=(b, a), daemon=True)
        t1.start()
        t2.start()
        t1.join()
        t2.join()


def _minimal_outer_env() -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")}


def _probe_netns(ns: str, uid: int, gid: int) -> tuple[bool, str]:
    if not _NETNS_NAME_RE.fullmatch(ns):
        return False, f"invalid FACTORY_NETNS {ns!r}"
    for binary in ("sudo", "ip", "setpriv"):
        if shutil.which(binary) is None:
            return False, f"missing required binary {binary!r} for FACTORY_NETNS"
    key = (ns, uid, gid)
    cached = _NETNS_PROBE_CACHE.get(key)
    if cached is not None:
        return cached
    cmd = [
        "sudo", "-n", "ip", "netns", "exec", ns,
        "setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups", "--no-new-privs",
        "--", "true",
    ]
    try:
        proc = subprocess.run(
            cmd,
            env=_minimal_outer_env(),
            capture_output=True,
            text=True,
            timeout=5,
            stdin=subprocess.DEVNULL,
        )
        if proc.returncode == 0:
            res = (True, "")
        else:
            msg = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
            res = (False, f"FACTORY_NETNS {ns!r} probe failed: {msg}")
    except (OSError, subprocess.SubprocessError) as exc:
        res = (False, f"FACTORY_NETNS {ns!r} probe failed: {exc}")
    _NETNS_PROBE_CACHE[key] = res
    return res


def _probe_unshare() -> tuple[bool, str]:
    global _UNSHARE_PROBE_CACHE
    if _UNSHARE_PROBE_CACHE is not None:
        return _UNSHARE_PROBE_CACHE
    if shutil.which("unshare") is None:
        _UNSHARE_PROBE_CACHE = (False, "unshare binary not found")
        return _UNSHARE_PROBE_CACHE
    try:
        proc = subprocess.run(
            ["unshare", "-rn", "true"],
            capture_output=True,
            text=True,
            timeout=5,
            stdin=subprocess.DEVNULL,
        )
        if proc.returncode == 0:
            _UNSHARE_PROBE_CACHE = (True, "")
        else:
            msg = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
            _UNSHARE_PROBE_CACHE = (False, f"unshare -rn unavailable: {msg}")
    except (OSError, subprocess.SubprocessError) as exc:
        _UNSHARE_PROBE_CACHE = (False, f"unshare -rn unavailable: {exc}")
    return _UNSHARE_PROBE_CACHE


def build_sandbox_command(
    args: list[str],
    env: dict[str, str],
) -> tuple[list[str], dict[str, str], Callable[[], None]]:
    """Wrap ``args`` and ``env`` in the active Linux netns backend, or fail closed if required."""
    ns = os.environ.get("FACTORY_NETNS", "").strip()
    if ns:
        uid = os.getuid()
        gid = os.getgid()
        ok, reason = _probe_netns(ns, uid, gid)
        if ok:
            policy = get_network_policy()
            cleanup: Callable[[], None] = _noop_cleanup
            inner_args = list(args)
            if policy.allowed_hosts:
                tmp_dir = tempfile.mkdtemp(prefix="sf-netns-")
                sock_path = Path(tmp_dir) / "proxy.sock"
                proxy = AllowlistConnectProxy(policy, unix_path=sock_path, guard_log=_GUARD_LOG)
                try:
                    proxy.start()
                except Exception:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                    raise
                inner_args = [sys.executable, "-c", _BRIDGE_SCRIPT, str(sock_path), *args]

                def _cleanup() -> None:
                    try:
                        proxy.stop()
                    finally:
                        shutil.rmtree(tmp_dir, ignore_errors=True)

                cleanup = _cleanup
            env_pairs = [f"{k}={v}" for k, v in env.items()]
            wrapped = [
                "sudo", "-n", "ip", "netns", "exec", ns,
                "setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups", "--no-new-privs",
                "--", "env", "-i", *env_pairs, *inner_args,
            ]
            return wrapped, _minimal_outer_env(), cleanup
    elif sys.platform.startswith("linux"):
        ok, reason = _probe_unshare()
        if ok:
            wrapped = [
                "unshare", "-rn", "--",
                "sh", "-c", 'ip link set lo up 2>/dev/null || true; exec "$@"', "--",
                *args,
            ]
            return wrapped, dict(env), _noop_cleanup
    else:
        reason = f"no Linux network namespace backend on {sys.platform}"

    if require_net_sandbox():
        if _GUARD_LOG is not None:
            _GUARD_LOG.record("net_sandbox", "sandbox_unavailable", reason)
        raise SandboxUnavailableError(reason)
    return list(args), dict(env), _noop_cleanup


def run_sandboxed(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: float,
) -> subprocess.CompletedProcess[str]:
    """Run ``args`` inside the network sandbox and always invoke cleanup afterwards."""
    cmd, outer_env, cleanup = build_sandbox_command(args, env)
    try:
        return subprocess.run(
            cmd,
            cwd=cwd,
            env=outer_env,
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    finally:
        cleanup()
