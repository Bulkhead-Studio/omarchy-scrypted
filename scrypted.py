#!/usr/bin/env python3
"""Scrypted API client, camera discovery, snapshot fetcher, and config manager.

Standard library only (Python 3.11+). Credentials are read from stdin and stored
in the system keyring via `secret-tool`; stream URLs and auth tokens stay in
mode-0600 files under `$XDG_RUNTIME_DIR/omarchy-scrypted` (falling back to
`${XDG_STATE_HOME:-~/.local/state}/omarchy-scrypted/runtime`) and are never
printed to stdout or passed in process command lines.
"""

from __future__ import annotations

import base64
import concurrent.futures
import json
import os
import re
import shutil
import socket
import ssl
import stat
import struct
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, Request, build_opener

KEYRING_SERVICE = "omarchy-scrypted"
MAX_CAMERAS = 64
MAX_WS_FRAME_BYTES = 16 * 1024 * 1024
MAX_HTTP_HEADER_BYTES = 16 * 1024
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 6 * 1024 * 1024
MAX_URL_LENGTH = 256
MAX_NAME_LENGTH = 80
LOGIN_TIMEOUT_SECONDS = 8.0
DISCOVER_TIMEOUT_SECONDS = 10.0
SNAPSHOT_TIMEOUT_SECONDS = 10.0
PROBE_TIMEOUT_SECONDS = 1.5
RTSP_PROBE_TIMEOUT_SECONDS = 0.45
JPEG_MAGIC = b"\xff\xd8\xff"

VALID_SIZES = ("small", "medium", "large")
VALID_CORNERS = ("bottom-right", "top-right", "bottom-left", "top-left")
CAMERA_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})

DEFAULT_CONFIG: dict[str, Any] = {
    "primaryUrl": "",
    "fallbackUrl": "",
    "username": "",
    "allowSelfSigned": False,
    "refreshSeconds": 3,
    "hiddenCameras": [],
    "pinnedCameras": [],
    "pipSize": "medium",
    "pipCorner": "bottom-right",
    "openWithAudio": False,
}


class ScryptedError(RuntimeError):
    """Structured error carrying a machine-readable status code for QML i18n."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def xdg_config_home() -> Path:
    raw = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".config"


def config_dir() -> Path:
    return xdg_config_home() / "omarchy"


def config_path() -> Path:
    return config_dir() / "scrypted.json"


def xdg_state_home() -> Path:
    raw = os.environ.get("XDG_STATE_HOME", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".local" / "state"


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if base:
        target = Path(base) / "omarchy-scrypted"
    else:
        parent = xdg_state_home() / "omarchy-scrypted"
        ensure_private_dir(parent)
        target = parent / "runtime"
    ensure_private_dir(target)
    return target


def ensure_private_dir(path: Path) -> None:
    if path.is_symlink():
        raise ScryptedError("ioError", "Refusing to follow symlinked directory.")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise ScryptedError("ioError", "Directory is not owned by the current user.")
    os.chmod(path, 0o700)


def write_private_bytes(path: Path, data: bytes, *, private_parent: bool = True) -> None:
    if private_parent:
        ensure_private_dir(path.parent)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ScryptedError("ioError", "Refusing to write through symlink.")
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def write_private_json(path: Path, payload: Any, *, private_parent: bool = True) -> None:
    encoded = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    write_private_bytes(path, encoded, private_parent=private_parent)


def read_json_file(path: Path, default: Any) -> Any:
    try:
        if not path.is_file() or path.is_symlink():
            return default
        raw = path.read_bytes()
        if len(raw) > MAX_JSON_BYTES:
            return default
        return json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return default


def sanitize_text(value: Any, max_len: int = MAX_NAME_LENGTH) -> str:
    text = CONTROL_RE.sub(" ", str(value or ""))
    text = text.replace("<", "").replace(">", "")
    text = " ".join(text.split())
    return text[:max_len]


def safe_camera_id(value: Any) -> str:
    cid = str(value or "").strip()
    if not CAMERA_ID_RE.match(cid) or ".." in cid:
        raise ScryptedError("invalidCamera", "Invalid camera identifier.")
    return cid


def validate_base_url(raw: Any, *, allow_empty: bool = False) -> str:
    text = str(raw or "").strip()
    if not text:
        if allow_empty:
            return ""
        raise ScryptedError("invalidUrl", "Server URL is required.")
    if len(text) > MAX_URL_LENGTH or CONTROL_RE.search(text) or any(ch.isspace() for ch in text):
        raise ScryptedError("invalidUrl", "Server URL contains invalid characters.")
    if "://" not in text:
        text = "https://" + text
    parsed = urlparse(text)
    if parsed.scheme != "https":
        raise ScryptedError("invalidUrl", "Server URL must use https.")
    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ScryptedError("invalidUrl", "Server URL must not embed credentials.")
    if parsed.query or parsed.fragment or parsed.params:
        raise ScryptedError("invalidUrl", "Server URL must not include query or fragment.")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ScryptedError("invalidUrl", "Server URL port is out of range.") from exc
    path = parsed.path.rstrip("/")
    clean = urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))
    return clean.rstrip("/")


def normalize_id_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in values[:MAX_CAMERAS]:
        try:
            cid = safe_camera_id(item)
        except ScryptedError:
            continue
        if cid not in seen:
            seen.add(cid)
            out.append(cid)
    return out


def normalize_config(raw: Any) -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return cfg
    try:
        cfg["primaryUrl"] = validate_base_url(raw.get("primaryUrl", ""), allow_empty=True)
    except ScryptedError:
        cfg["primaryUrl"] = ""
    try:
        cfg["fallbackUrl"] = validate_base_url(raw.get("fallbackUrl", ""), allow_empty=True)
    except ScryptedError:
        cfg["fallbackUrl"] = ""
    cfg["username"] = sanitize_text(raw.get("username", ""), max_len=64)
    cfg["allowSelfSigned"] = bool(raw.get("allowSelfSigned", False))
    try:
        refresh = int(raw.get("refreshSeconds", 3))
    except (TypeError, ValueError):
        refresh = 3
    cfg["refreshSeconds"] = 0 if refresh <= 0 else max(1, min(30, refresh))
    cfg["hiddenCameras"] = normalize_id_list(raw.get("hiddenCameras", []))
    cfg["pinnedCameras"] = normalize_id_list(raw.get("pinnedCameras", []))
    size = str(raw.get("pipSize", "medium")).strip().lower()
    cfg["pipSize"] = size if size in VALID_SIZES else "medium"
    corner = str(raw.get("pipCorner", "bottom-right")).strip().lower()
    cfg["pipCorner"] = corner if corner in VALID_CORNERS else "bottom-right"
    cfg["openWithAudio"] = bool(raw.get("openWithAudio", False))
    return cfg


def load_config() -> dict[str, Any]:
    return normalize_config(read_json_file(config_path(), {}))


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    clean = normalize_config(cfg)
    write_private_json(config_path(), clean, private_parent=False)
    return clean


def secret_tool_available() -> bool:
    return shutil.which("secret-tool") is not None


def mpv_available() -> bool:
    return shutil.which("mpv") is not None


def keyring_store(username: str, password: str) -> None:
    if not secret_tool_available():
        raise ScryptedError("keyringUnavailable", "secret-tool is not installed.")
    if not username:
        raise ScryptedError("invalidCredentials", "Username is required.")
    res = subprocess.run(
        [
            "secret-tool",
            "store",
            "--label=Omarchy Scrypted",
            "service",
            KEYRING_SERVICE,
            "account",
            username,
        ],
        input=password,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    if res.returncode != 0:
        raise ScryptedError("keyringUnavailable", "Could not store password in keyring.")


def keyring_lookup(username: str) -> str:
    if not username or not secret_tool_available():
        return ""
    res = subprocess.run(
        ["secret-tool", "lookup", "service", KEYRING_SERVICE, "account", username],
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )
    if res.returncode != 0:
        return ""
    return res.stdout.rstrip("\r\n")


def keyring_clear(username: str = "") -> None:
    if not secret_tool_available():
        return
    # Clear every entry for this service so an older username cannot leave a secret behind.
    cmd = ["secret-tool", "clear", "service", KEYRING_SERVICE]
    if username:
        subprocess.run(
            [*cmd, "account", username],
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )
    subprocess.run(
        cmd,
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )


def ssl_context(allow_self_signed: bool) -> ssl.SSLContext:
    if allow_self_signed:
        return ssl._create_unverified_context()
    return ssl.create_default_context()


class _NoRedirectHandler(HTTPRedirectHandler):
    """Refuse HTTP redirects so login credentials and Bearer tokens never leave the target host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        if fp is not None:
            try:
                fp.close()
            except OSError:
                pass
        raise HTTPError(req.full_url, code, f"Redirect refused ({msg})", headers, None)


class _RejectHttpHandler(HTTPHandler):
    """Refuse cleartext HTTP requests at the transport layer as defense-in-depth."""

    def http_open(self, req):  # type: ignore[override]
        raise ScryptedError("invalidUrl", "Server URL must use https.")


def open_no_redirect(req: Request, *, allow_self_signed: bool, timeout: float):
    if urlparse(req.full_url).scheme != "https":
        raise ScryptedError("invalidUrl", "Server URL must use https.")
    opener = build_opener(
        _NoRedirectHandler(),
        _RejectHttpHandler(),
        HTTPSHandler(context=ssl_context(allow_self_signed)),
    )
    return opener.open(req, timeout=timeout)


def session_path() -> Path:
    return runtime_dir() / "session.json"


def streams_path() -> Path:
    return runtime_dir() / "streams.json"


def cameras_cache_path() -> Path:
    return runtime_dir() / "cameras.json"


def snapshot_cache_path(camera_id: str) -> Path:
    cid = safe_camera_id(camera_id)
    return runtime_dir() / f"snap-{cid}.jpg"


def tcp_reachable(host: str, port: int, timeout: float = PROBE_TIMEOUT_SECONDS) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def pick_active_server(cfg: dict[str, Any]) -> tuple[str, str]:
    """Return (base_url, route) trying primaryUrl first and optional fallbackUrl second."""
    primary = validate_base_url(cfg.get("primaryUrl") or "", allow_empty=True)
    fallback = validate_base_url(cfg.get("fallbackUrl") or "", allow_empty=True)
    if not primary and not fallback:
        raise ScryptedError("unconfigured", "Configure a Scrypted server URL first.")
    candidates: list[tuple[str, str]] = []
    if primary:
        candidates.append((primary, "primary"))
    if fallback and fallback != primary:
        candidates.append((fallback, "fallback"))

    for base_url, route in candidates:
        parsed = urlparse(base_url)
        port = parsed.port or 443
        if parsed.hostname and tcp_reachable(parsed.hostname, port, timeout=PROBE_TIMEOUT_SECONDS):
            return base_url, route

    # Let the primary attempt surface a descriptive TLS/auth/network error if probes failed.
    return candidates[0]


def login_scrypted(
    base_url: str,
    username: str,
    password: str,
    *,
    allow_self_signed: bool,
) -> tuple[str, float]:
    clean_url = validate_base_url(base_url)
    body = json.dumps(
        {"username": username, "password": password, "maxAge": 3_600_000}
    ).encode("utf-8")
    req = Request(
        f"{clean_url}/login",
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with open_no_redirect(
            req, allow_self_signed=allow_self_signed, timeout=LOGIN_TIMEOUT_SECONDS
        ) as resp:
            raw = resp.read(MAX_JSON_BYTES + 1)
    except HTTPError as exc:
        code = exc.code
        exc.close()
        if code in (401, 403):
            raise ScryptedError("authFailed", "Scrypted rejected the login credentials.") from exc
        raise ScryptedError("unreachable", f"Scrypted returned HTTP {code}.") from exc
    except ssl.SSLCertVerificationError as exc:
        raise ScryptedError("tlsError", "TLS certificate verification failed.") from exc
    except URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, ssl.SSLCertVerificationError):
            raise ScryptedError("tlsError", "TLS certificate verification failed.") from exc
        raise ScryptedError("unreachable", "Could not connect to Scrypted.") from exc
    except OSError as exc:
        raise ScryptedError("unreachable", "Could not connect to Scrypted.") from exc

    if len(raw) > MAX_JSON_BYTES:
        raise ScryptedError("protocolError", "Login response exceeded size limit.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ScryptedError("protocolError", "Invalid JSON from Scrypted login.") from exc
    if not isinstance(payload, dict) or payload.get("error"):
        raise ScryptedError("authFailed", "Scrypted rejected the login credentials.")
    auth = payload.get("authorization")
    if not isinstance(auth, str) or not auth.startswith("Bearer ") or CONTROL_RE.search(auth):
        raise ScryptedError("authFailed", "Scrypted login did not return a bearer token.")
    expires_at = time.time() + 3000.0
    return auth, expires_at


def ensure_session(cfg: dict[str, Any], *, force_refresh: bool = False) -> dict[str, Any]:
    primary = validate_base_url(cfg.get("primaryUrl") or "", allow_empty=True)
    fallback = validate_base_url(cfg.get("fallbackUrl") or "", allow_empty=True)
    allowed_urls = {url for url in (primary, fallback) if url}
    if not allowed_urls:
        raise ScryptedError("unconfigured", "Configure a Scrypted server URL first.")

    now = time.time()
    cached = read_json_file(session_path(), {})
    if not force_refresh and isinstance(cached, dict):
        try:
            cached_url = validate_base_url(cached.get("baseUrl") or "", allow_empty=False)
            cached_expires = float(cached.get("expiresAt", 0))
        except (ScryptedError, TypeError, ValueError):
            cached_url = ""
            cached_expires = 0.0
        cached_auth = cached.get("authorization")
        if (
            isinstance(cached_auth, str)
            and cached_auth.startswith("Bearer ")
            and not CONTROL_RE.search(cached_auth)
            and cached_expires > now + 60
            and cached_url in allowed_urls
            and cached.get("username") == cfg.get("username")
        ):
            return {**cached, "baseUrl": cached_url}

    username = str(cfg.get("username") or "").strip()
    if not username:
        raise ScryptedError("unconfigured", "Username is not configured.")
    password = keyring_lookup(username)
    if not password:
        raise ScryptedError("authRequired", "Password not found in system keyring.")

    base_url, route = pick_active_server(cfg)
    auth, expires_at = login_scrypted(
        base_url,
        username,
        password,
        allow_self_signed=bool(cfg.get("allowSelfSigned", False)),
    )
    session = {
        "baseUrl": base_url,
        "route": route,
        "username": username,
        "authorization": auth,
        "expiresAt": expires_at,
    }
    write_private_json(session_path(), session)
    return session


def rewrite_rtsp_url(raw_url: str, server_base_url: str, *, live_edge: bool = True) -> str:
    text = str(raw_url or "").strip()
    if not text:
        return ""
    try:
        parsed = urlparse(text)
        port = parsed.port
    except ValueError:
        return ""
    if parsed.scheme not in ("rtsp", "rtsps") or not parsed.hostname:
        return ""
    try:
        server = urlparse(server_base_url)
    except ValueError:
        return ""
    host = parsed.hostname
    if host.lower() in LOOPBACK_HOSTS and server.hostname:
        host = server.hostname
    netloc = f"[{host}]" if ":" in host else host
    if port:
        netloc = f"{netloc}:{port}"
    if parsed.username is not None:
        creds = parsed.username
        if parsed.password is not None:
            creds = f"{creds}:{parsed.password}"
        netloc = f"{creds}@{netloc}"
    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
    if live_edge and not any(k == "prebuffer" for k, _ in query_pairs):
        query_pairs.append(("prebuffer", "0"))
    query = urlencode(query_pairs)
    return urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, query, ""))


def probe_rtsp_url(rtsp_url: str, timeout: float = RTSP_PROBE_TIMEOUT_SECONDS) -> bool:
    if not rtsp_url:
        return False
    try:
        parsed = urlparse(rtsp_url)
        port = parsed.port or (322 if parsed.scheme == "rtsps" else 554)
    except ValueError:
        return False
    if not parsed.hostname:
        return False
    return tcp_reachable(parsed.hostname, port, timeout=timeout)


class ScryptedRpcClient:
    """Minimal stdlib RFC6455 WebSocket + Engine.IO v4 client for Scrypted RPC."""

    def __init__(
        self,
        base_url: str,
        authorization: str,
        *,
        allow_self_signed: bool = False,
        timeout: float = DISCOVER_TIMEOUT_SECONDS,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.authorization = authorization
        self.allow_self_signed = allow_self_signed
        self.timeout = timeout
        self.sock: socket.socket | None = None
        self._buf = b""
        self._req_counter = 0
        self.api_proxy_id: str | None = None
        self.system_state: dict[str, Any] = {}

    def __enter__(self) -> ScryptedRpcClient:
        self.connect()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def close(self) -> None:
        if self.sock is not None:
            try:
                self._ws_send(b"", opcode=0x8)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def connect(self) -> None:
        clean_url = validate_base_url(self.base_url)
        if not isinstance(self.authorization, str) or CONTROL_RE.search(self.authorization):
            raise ScryptedError("authFailed", "Invalid Scrypted session token.")
        parsed = urlparse(clean_url)
        host = parsed.hostname
        if not host:
            raise ScryptedError("invalidUrl", "Invalid server host.")
        port = parsed.port or 443
        try:
            raw = socket.create_connection((host, port), timeout=self.timeout)
            try:
                ctx = ssl_context(self.allow_self_signed)
                self.sock = ctx.wrap_socket(raw, server_hostname=host)
            except BaseException:
                raw.close()
                raise
            self.sock.settimeout(self.timeout)
        except ssl.SSLCertVerificationError as exc:
            raise ScryptedError("tlsError", "TLS certificate verification failed.") from exc
        except OSError as exc:
            raise ScryptedError("unreachable", "Could not connect to Scrypted RPC.") from exc

        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        base_path = parsed.path.rstrip("/")
        ws_path = f"{base_path}/endpoint/@scrypted/core/engine.io/api/?EIO=4&transport=websocket"
        host_hdr = f"{host}:{port}" if parsed.port else host
        handshake = (
            f"GET {ws_path} HTTP/1.1\r\n"
            f"Host: {host_hdr}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            f"Authorization: {self.authorization}\r\n"
            "\r\n"
        ).encode("ascii")
        assert self.sock is not None
        self.sock.sendall(handshake)

        self._buf = b""
        while b"\r\n\r\n" not in self._buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ScryptedError("protocolError", "Unexpected EOF during WebSocket upgrade.")
            self._buf += chunk
            if len(self._buf) > MAX_HTTP_HEADER_BYTES:
                raise ScryptedError("protocolError", "WebSocket handshake header too large.")

        header_bytes, self._buf = self._buf.split(b"\r\n\r\n", 1)
        status_line = header_bytes.split(b"\r\n", 1)[0].decode("ascii", "replace")
        if " 401 " in status_line or " 403 " in status_line:
            raise ScryptedError("authFailed", "Scrypted rejected session token.")
        if " 101 " not in status_line:
            raise ScryptedError("protocolError", f"WebSocket upgrade rejected: {status_line}")

        self._handshake_rpc()

    def _recv_exact(self, count: int) -> bytes:
        assert self.sock is not None
        while len(self._buf) < count:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("WebSocket closed")
            self._buf += chunk
        out = self._buf[:count]
        self._buf = self._buf[count:]
        return out

    def _ws_send(self, data: str | bytes, *, opcode: int = 0x1) -> None:
        assert self.sock is not None
        payload = data.encode("utf-8") if isinstance(data, str) else data
        mask = os.urandom(4)
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _ws_recv(self) -> str | bytes:
        fragments: list[bytes] = []
        first_opcode: int | None = None
        total = 0
        while True:
            head = self._recv_exact(2)
            fin = (head[0] & 0x80) != 0
            opcode = head[0] & 0x0F
            masked = (head[1] & 0x80) != 0
            length = head[1] & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            if length > MAX_WS_FRAME_BYTES or total + length > MAX_WS_FRAME_BYTES:
                raise ScryptedError("protocolError", "Scrypted RPC frame exceeded size limit.")
            mask = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length)
            if masked:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
            if opcode == 0x9:
                self._ws_send(payload, opcode=0xA)
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x8:
                raise EOFError("WebSocket close frame")
            if first_opcode is None:
                first_opcode = opcode
            fragments.append(payload)
            total += len(payload)
            if fin:
                combined = b"".join(fragments)
                return combined.decode("utf-8", "replace") if first_opcode == 0x1 else combined

    def _eio_send(self, obj: dict[str, Any]) -> None:
        self._ws_send("4" + json.dumps(obj, separators=(",", ":")))

    def _eio_recv_rpc(self) -> dict[str, Any]:
        for _ in range(256):
            frame = self._ws_recv()
            if isinstance(frame, bytes):
                continue
            if frame == "2":
                self._ws_send("3")
                continue
            if frame.startswith("0") or frame == "3":
                continue
            if frame.startswith("4"):
                decoded = json.loads(frame[1:])
                if isinstance(decoded, dict):
                    return decoded
        raise ScryptedError("protocolError", "Exceeded Engine.IO frame limit.")

    def _handshake_rpc(self) -> None:
        for _ in range(128):
            msg = self._eio_recv_rpc()
            mtype = msg.get("type")
            if mtype == "param" and msg.get("param") == "getRemote":
                self._eio_send(
                    {
                        "type": "result",
                        "id": msg["id"],
                        "result": {
                            "__remote_proxy_id": "fn_getRemote",
                            "__remote_constructor_name": "Function",
                        },
                    }
                )
            elif mtype == "apply" and msg.get("proxyId") == "fn_getRemote":
                args = msg.get("args") or []
                if args and isinstance(args[0], dict):
                    pid = args[0].get("__remote_proxy_id")
                    if isinstance(pid, str):
                        self.api_proxy_id = pid
                self._eio_send(
                    {
                        "type": "result",
                        "id": msg["id"],
                        "result": {
                            "__remote_proxy_id": "obj_remote",
                            "__remote_constructor_name": "Object",
                        },
                    }
                )
            elif (
                mtype == "apply"
                and msg.get("proxyId") == "obj_remote"
                and msg.get("method") == "setSystemState"
            ):
                args = msg.get("args") or []
                if args and isinstance(args[0], dict):
                    self.system_state = args[0]
                if msg.get("id"):
                    self._eio_send({"type": "result", "id": msg["id"], "result": None})
                return
            elif mtype == "apply" and msg.get("id"):
                self._eio_send({"type": "result", "id": msg["id"], "result": None})
        raise ScryptedError("protocolError", "Timed out waiting for Scrypted system state.")

    def call(self, proxy_id: str, method: str, args: list[Any]) -> Any:
        self._req_counter += 1
        call_id = f"c{self._req_counter}"
        self._eio_send(
            {
                "type": "apply",
                "id": call_id,
                "proxyId": proxy_id,
                "method": method,
                "args": args,
            }
        )
        for _ in range(256):
            msg = self._eio_recv_rpc()
            if msg.get("type") == "result" and msg.get("id") == call_id:
                if msg.get("throw"):
                    raise ScryptedError("protocolError", "Scrypted RPC method threw an error.")
                return msg.get("result")
            if msg.get("type") == "apply" and msg.get("id"):
                self._eio_send({"type": "result", "id": msg["id"], "result": None})
        raise ScryptedError("protocolError", "Scrypted RPC call timed out.")


def extract_cameras_from_rpc(
    client: ScryptedRpcClient,
    base_url: str,
    *,
    allow_self_signed: bool,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    cameras: list[dict[str, Any]] = []
    streams: dict[str, dict[str, Any]] = {}
    state = client.system_state
    if not isinstance(state, dict):
        return cameras, streams

    for raw_id, entry in state.items():
        if len(cameras) >= MAX_CAMERAS:
            break
        if not isinstance(entry, dict):
            continue
        dtype = (entry.get("type") or {}).get("value")
        if dtype not in ("Camera", "Doorbell"):
            continue
        try:
            cid = safe_camera_id(raw_id)
        except ScryptedError:
            continue
        ifaces = (entry.get("interfaces") or {}).get("value") or []
        if not isinstance(ifaces, list):
            ifaces = []
        name = sanitize_text((entry.get("name") or {}).get("value") or f"Camera {cid}")
        room = entry.get("room")
        if isinstance(room, dict):
            room = room.get("value")
        online = bool((entry.get("online") or {}).get("value", True))
        has_snapshot = "Camera" in ifaces
        has_motion = "MotionSensor" in ifaces
        motion_detected = bool((entry.get("motionDetected") or {}).get("value", False))

        resolution = ""
        codec = ""
        rtsp_raw = ""
        rtsp_muted_raw = ""
        if client.api_proxy_id and "Settings" in ifaces:
            try:
                dev_proxy = client.call(client.api_proxy_id, "getDeviceById", [cid])
                if isinstance(dev_proxy, dict) and dev_proxy.get("__remote_proxy_id"):
                    settings = client.call(dev_proxy["__remote_proxy_id"], "getSettings", [])
                    if isinstance(settings, list):
                        for item in settings:
                            if not isinstance(item, dict):
                                continue
                            key = item.get("key")
                            val = item.get("value")
                            if key == "prebuffer:detectedResolution" and val:
                                resolution = sanitize_text(val, max_len=48)
                            elif key == "prebuffer:detectedCodec" and val:
                                codec = sanitize_text(val, max_len=32)
                            elif key == "prebuffer:rtspRebroadcastUrl" and val:
                                rtsp_raw = str(val)
                            elif key == "prebuffer:rtspRebroadcastMutedUrl" and val:
                                rtsp_muted_raw = str(val)
            except ScryptedError:
                pass

        rtsp_url = rewrite_rtsp_url(rtsp_raw, base_url, live_edge=True)
        rtsp_muted_url = rewrite_rtsp_url(rtsp_muted_raw, base_url, live_edge=True)
        snap_path = snapshot_cache_path(cid)
        snap_ts = int(snap_path.stat().st_mtime * 1000) if snap_path.is_file() else 0

        streams[cid] = {
            "id": cid,
            "name": name,
            "rtspUrl": rtsp_url,
            "rtspMutedUrl": rtsp_muted_url,
            "rtspReachable": False,
            "snapshotUrl": (
                f"{base_url.rstrip('/')}/endpoint/@scrypted/snapshot/hotlink-ok/"
                f"{cid}/Camera/frame.jpg"
            ),
            "baseUrl": base_url.rstrip("/"),
            "allowSelfSigned": allow_self_signed,
        }
        cameras.append(
            {
                "id": cid,
                "name": name,
                "type": dtype,
                "online": online,
                "hasSnapshot": has_snapshot,
                "hasRtsp": bool(rtsp_url),
                "rtspReachable": False,
                "hasMotion": has_motion,
                "motionDetected": motion_detected,
                "resolution": resolution,
                "codec": codec,
                "room": sanitize_text(room, max_len=60) if isinstance(room, str) else "",
                "snapshotPath": str(snap_path) if snap_ts else "",
                "snapshotTs": snap_ts,
            }
        )

    # Probe RTSP TCP reachability in parallel (deduplicated by host:port).
    port_targets: dict[tuple[str, int], bool] = {}
    for cid, stream in streams.items():
        url = stream.get("rtspUrl") or ""
        if not url:
            continue
        parsed = urlparse(url)
        if parsed.hostname:
            port = parsed.port or (322 if parsed.scheme == "rtsps" else 554)
            port_targets[(parsed.hostname, port)] = False

    if port_targets:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(port_targets))) as pool:
            futs = {
                pool.submit(tcp_reachable, host, port, RTSP_PROBE_TIMEOUT_SECONDS): (host, port)
                for host, port in port_targets
            }
            for fut, key in futs.items():
                try:
                    port_targets[key] = bool(fut.result())
                except Exception:
                    port_targets[key] = False

    for cam in cameras:
        stream = streams[cam["id"]]
        url = stream.get("rtspUrl") or ""
        if url:
            parsed = urlparse(url)
            if parsed.hostname:
                port = parsed.port or (322 if parsed.scheme == "rtsps" else 554)
                reachable = port_targets.get((parsed.hostname, port), False)
                stream["rtspReachable"] = reachable
                cam["rtspReachable"] = reachable

    return cameras, streams


def _hydrate_snapshot_meta(cameras: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for cam in cameras:
        if isinstance(cam, dict) and cam.get("id"):
            try:
                sp = snapshot_cache_path(cam["id"])
                if sp.is_file():
                    cam["snapshotPath"] = str(sp)
                    cam["snapshotTs"] = int(sp.stat().st_mtime * 1000)
                else:
                    cam["snapshotPath"] = ""
                    cam["snapshotTs"] = 0
            except ScryptedError:
                pass
    return cameras


def _prune_stale_snapshots(active_ids: set[str], hidden_ids: set[str]) -> None:
    keep = active_ids - hidden_ids
    for snap in runtime_dir().glob("snap-*.jpg"):
        if snap.is_symlink() or not snap.is_file():
            continue
        cid = snap.name[len("snap-") : -len(".jpg")]
        if cid not in keep:
            try:
                snap.unlink()
            except OSError:
                pass


def discover_cameras(cfg: dict[str, Any], *, max_age_seconds: int = 0) -> dict[str, Any]:
    if max_age_seconds > 0:
        cached = read_json_file(cameras_cache_path(), {})
        streams = read_json_file(streams_path(), {})
        updated_ms = int(cached.get("updatedAt") or 0) if isinstance(cached, dict) else 0
        age_s = (time.time() * 1000 - updated_ms) / 1000.0 if updated_ms > 0 else 1e9
        if (
            isinstance(cached, dict)
            and isinstance(cached.get("cameras"), list)
            and cached["cameras"]
            and isinstance(streams, dict)
            and streams
            and 0 <= age_s < max_age_seconds
        ):
            return {
                "status": "ok",
                "cached": True,
                "route": cached.get("route", "primary"),
                "cameras": _hydrate_snapshot_meta(cached["cameras"]),
            }

    allow_self_signed = bool(cfg.get("allowSelfSigned", False))
    for attempt in range(2):
        session = ensure_session(cfg, force_refresh=(attempt == 1))
        try:
            with ScryptedRpcClient(
                session["baseUrl"],
                session["authorization"],
                allow_self_signed=allow_self_signed,
            ) as client:
                cameras, streams = extract_cameras_from_rpc(
                    client,
                    session["baseUrl"],
                    allow_self_signed=allow_self_signed,
                )
            write_private_json(streams_path(), streams)
            write_private_json(
                cameras_cache_path(),
                {
                    "route": session.get("route", "primary"),
                    "updatedAt": int(time.time() * 1000),
                    "cameras": cameras,
                },
            )
            _prune_stale_snapshots(set(streams.keys()), set(cfg.get("hiddenCameras") or []))
            return {
                "status": "ok",
                "cached": False,
                "route": session.get("route", "primary"),
                "cameras": cameras,
            }
        except ScryptedError as exc:
            if exc.code in ("authFailed", "unreachable") and attempt == 0:
                continue
            raise
    raise ScryptedError("authFailed", "Could not authenticate with Scrypted.")


def fetch_snapshot_jpeg(
    base_url: str,
    authorization: str,
    camera_id: str,
    *,
    width: int = 640,
    allow_self_signed: bool = False,
    timeout: float = SNAPSHOT_TIMEOUT_SECONDS,
) -> bytes:
    clean_url = validate_base_url(base_url)
    cid = safe_camera_id(camera_id)
    clamped_width = max(160, min(1920, int(width)))
    timeout_ms = int(max(3000, min(20000, timeout * 1000)))
    url = (
        f"{clean_url}/endpoint/@scrypted/snapshot/hotlink-ok/"
        f"{cid}/Camera/frame.jpg?width={clamped_width}&timeout={timeout_ms}"
    )
    req = Request(url, headers={"Authorization": authorization})
    try:
        with open_no_redirect(req, allow_self_signed=allow_self_signed, timeout=timeout) as resp:
            ctype = str(resp.headers.get("Content-Type", "")).lower()
            data = resp.read(MAX_SNAPSHOT_BYTES + 1)
    except HTTPError as exc:
        code = exc.code
        exc.close()
        if code in (401, 403):
            raise ScryptedError("authFailed", "Snapshot authorization expired.") from exc
        raise ScryptedError("snapshotFailed", f"Snapshot HTTP {code}.") from exc
    except ssl.SSLCertVerificationError as exc:
        raise ScryptedError("tlsError", "TLS certificate verification failed.") from exc
    except URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, ssl.SSLCertVerificationError):
            raise ScryptedError("tlsError", "TLS certificate verification failed.") from exc
        raise ScryptedError("snapshotFailed", "Snapshot request failed.") from exc
    except OSError as exc:
        raise ScryptedError("snapshotFailed", "Snapshot request failed.") from exc

    if len(data) > MAX_SNAPSHOT_BYTES:
        raise ScryptedError("snapshotFailed", "Snapshot exceeded maximum size.")
    if ("image/jpeg" not in ctype and "image/jpg" not in ctype) or not data.startswith(JPEG_MAGIC):
        raise ScryptedError("snapshotFailed", "Snapshot payload was not a valid JPEG.")
    return data


def fetch_snapshots(
    cfg: dict[str, Any],
    camera_ids: list[str],
    *,
    width: int = 640,
) -> dict[str, Any]:
    ids = normalize_id_list(camera_ids)
    if not ids:
        cached = read_json_file(cameras_cache_path(), {})
        hidden = set(cfg.get("hiddenCameras") or [])
        ids = [
            c["id"]
            for c in (cached.get("cameras") or [])
            if isinstance(c, dict)
            and c.get("id")
            and c.get("online", True)
            and c["id"] not in hidden
        ][:16]
    if not ids:
        return {"status": "ok", "updated": {}}

    allow_self_signed = bool(cfg.get("allowSelfSigned", False))
    session = ensure_session(cfg)

    def grab_one(cid: str, sess: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        try:
            data = fetch_snapshot_jpeg(
                sess["baseUrl"],
                sess["authorization"],
                cid,
                width=width,
                allow_self_signed=allow_self_signed,
            )
            dest = snapshot_cache_path(cid)
            write_private_bytes(dest, data)
            return cid, {"ok": True, "path": str(dest), "ts": int(time.time() * 1000)}
        except ScryptedError as exc:
            return cid, {"ok": False, "error": exc.code}

    results: dict[str, dict[str, Any]] = {}
    auth_expired = False
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(ids))) as pool:
        for cid, info in pool.map(lambda c: grab_one(c, session), ids):
            if info.get("error") == "authFailed":
                auth_expired = True
            results[cid] = info

    all_failed = bool(results) and all(not info.get("ok") for info in results.values())
    if auth_expired or all_failed:
        session = ensure_session(cfg, force_refresh=True)
        retry_ids = [cid for cid, info in results.items() if not info.get("ok")]
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(retry_ids))) as pool:
            for cid, info in pool.map(lambda c: grab_one(c, session), retry_ids):
                results[cid] = info

    return {
        "status": "ok",
        "route": session.get("route", "primary"),
        "updated": results,
    }


def save_user_snapshot(cfg: dict[str, Any], camera_id: str) -> dict[str, Any]:
    cid = safe_camera_id(camera_id)
    allow_self_signed = bool(cfg.get("allowSelfSigned", False))
    data: bytes | None = None
    for attempt in range(2):
        session = ensure_session(cfg, force_refresh=(attempt == 1))
        try:
            data = fetch_snapshot_jpeg(
                session["baseUrl"],
                session["authorization"],
                cid,
                width=1920,
                allow_self_signed=allow_self_signed,
                timeout=15.0,
            )
            break
        except ScryptedError as exc:
            if exc.code == "authFailed" and attempt == 0:
                continue
            raise
    assert data is not None

    streams = read_json_file(streams_path(), {})
    cam_name = sanitize_text((streams.get(cid) or {}).get("name") or f"camera-{cid}", max_len=40)
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", cam_name).strip("-").lower() or f"camera-{cid}"
    pictures = Path.home() / "Pictures" / "Scrypted"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = pictures / f"{slug}-{stamp}.jpg"
    write_private_bytes(dest, data, private_parent=False)

    copied = False
    wl_copy = shutil.which("wl-copy")
    if wl_copy:
        try:
            # wl-copy forks into the background; close stdout/stderr pipes so it returns immediately.
            res = subprocess.run(
                [wl_copy, "--type", "image/jpeg"],
                input=data,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4,
                check=False,
            )
            copied = res.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            copied = False

    return {"status": "saved", "path": str(dest), "copied": copied, "cameraId": cid}


def read_stdin_json() -> dict[str, Any]:
    raw = sys.stdin.read(MAX_JSON_BYTES + 1)
    if len(raw) > MAX_JSON_BYTES:
        raise ScryptedError("protocolError", "Input payload too large.")
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ScryptedError("protocolError", "Invalid JSON input.") from exc
    if not isinstance(parsed, dict):
        raise ScryptedError("protocolError", "Expected JSON object input.")
    return parsed


def build_status() -> dict[str, Any]:
    cfg = load_config()
    has_pw = bool(cfg["username"] and keyring_lookup(cfg["username"]))
    cached = read_json_file(cameras_cache_path(), {})
    cameras = cached.get("cameras") if isinstance(cached, dict) else []
    if not isinstance(cameras, list):
        cameras = []
    # Refresh cached snapshot timestamps on disk.
    for cam in cameras:
        if isinstance(cam, dict) and cam.get("id"):
            try:
                sp = snapshot_cache_path(cam["id"])
                if sp.is_file():
                    cam["snapshotPath"] = str(sp)
                    cam["snapshotTs"] = int(sp.stat().st_mtime * 1000)
                else:
                    cam["snapshotPath"] = ""
                    cam["snapshotTs"] = 0
            except ScryptedError:
                pass
    return {
        "status": "ok",
        "config": cfg,
        "configured": bool(cfg["primaryUrl"] and cfg["username"] and has_pw),
        "hasPassword": has_pw,
        "mpvAvailable": mpv_available(),
        "secretToolAvailable": secret_tool_available(),
        "route": cached.get("route", "") if isinstance(cached, dict) else "",
        "cameras": cameras,
    }


def handle_configure(payload: dict[str, Any]) -> dict[str, Any]:
    current = load_config()
    primary = validate_base_url(payload.get("primaryUrl", current["primaryUrl"]), allow_empty=False)
    fallback = validate_base_url(payload.get("fallbackUrl", current["fallbackUrl"]), allow_empty=True)
    username = sanitize_text(payload.get("username", current["username"]), max_len=64)
    if not username:
        raise ScryptedError("invalidCredentials", "Username is required.")
    allow_self_signed = bool(payload.get("allowSelfSigned", current["allowSelfSigned"]))
    password = str(payload.get("password") or "")

    existing_pw = keyring_lookup(username)
    effective_pw = password if password else existing_pw
    if not effective_pw:
        raise ScryptedError("invalidCredentials", "Password is required.")

    candidate_cfg = dict(current)
    candidate_cfg.update(
        {
            "primaryUrl": primary,
            "fallbackUrl": fallback,
            "username": username,
            "allowSelfSigned": allow_self_signed,
        }
    )
    for pref in ("refreshSeconds", "hiddenCameras", "pinnedCameras", "pipSize", "pipCorner", "openWithAudio"):
        if pref in payload:
            candidate_cfg[pref] = payload[pref]

    # Verify login against the server before saving credentials.
    base_url, route = pick_active_server(candidate_cfg)
    auth, expires_at = login_scrypted(
        base_url,
        username,
        effective_pw,
        allow_self_signed=allow_self_signed,
    )
    if password:
        keyring_store(username, password)
    saved = save_config(candidate_cfg)
    write_private_json(
        session_path(),
        {
            "baseUrl": base_url,
            "route": route,
            "username": username,
            "authorization": auth,
            "expiresAt": expires_at,
        },
    )
    discovery = discover_cameras(saved)
    return {
        "status": "ok",
        "config": saved,
        "configured": True,
        "hasPassword": True,
        "route": discovery.get("route", route),
        "cameras": discovery.get("cameras", []),
    }


def handle_preferences(payload: dict[str, Any]) -> dict[str, Any]:
    current = load_config()
    for key in (
        "refreshSeconds",
        "hiddenCameras",
        "pinnedCameras",
        "pipSize",
        "pipCorner",
        "openWithAudio",
        "allowSelfSigned",
    ):
        if key in payload:
            current[key] = payload[key]
    saved = save_config(current)
    return {"status": "ok", "config": saved}


def handle_signout() -> dict[str, Any]:
    cfg = load_config()
    keyring_clear(str(cfg.get("username") or ""))
    rdir = runtime_dir()
    for item in rdir.glob("*"):
        if item.is_file() and not item.is_symlink():
            try:
                item.unlink()
            except OSError:
                pass
    cfg["username"] = ""
    saved = save_config(cfg)
    return {
        "status": "ok",
        "config": saved,
        "configured": False,
        "hasPassword": False,
        "cameras": [],
    }


def emit(payload: dict[str, Any]) -> int:
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    action = args[0] if args else "status"
    try:
        if action == "status":
            return emit(build_status())
        if action == "configure":
            return emit(handle_configure(read_stdin_json()))
        if action == "preferences":
            return emit(handle_preferences(read_stdin_json()))
        if action == "signout":
            return emit(handle_signout())
        if action == "discover":
            cfg = load_config()
            if not cfg["primaryUrl"] or not cfg["username"]:
                raise ScryptedError("unconfigured", "Scrypted is not configured.")
            max_age = 0
            if len(args) >= 3 and args[1] == "--max-age" and args[2].isdigit():
                max_age = min(3600, int(args[2]))
            return emit(discover_cameras(cfg, max_age_seconds=max_age))
        if action == "snapshots":
            cfg = load_config()
            raw_ids = args[1].split(",") if len(args) > 1 and args[1] else []
            width = int(args[2]) if len(args) > 2 and args[2].isdigit() else 640
            return emit(fetch_snapshots(cfg, raw_ids, width=width))
        if action == "save-snapshot":
            if len(args) < 2:
                raise ScryptedError("invalidCamera", "Camera ID is required.")
            cfg = load_config()
            return emit(save_user_snapshot(cfg, args[1]))
        raise ScryptedError("unknownAction", f"Unknown action: {action}")
    except ScryptedError as exc:
        return emit({"status": exc.code, "error": exc.detail})
    except Exception:
        return emit({"status": "error", "error": "Unexpected error in Scrypted helper."})


if __name__ == "__main__":
    raise SystemExit(main())
