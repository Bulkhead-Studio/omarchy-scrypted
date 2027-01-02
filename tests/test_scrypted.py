"""Unit tests for scrypted.py and pip.py (fully isolated, no live Scrypted or desktop required)."""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import socket
import ssl
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.request import Request

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pip as pip_mod  # noqa: E402
import scrypted  # noqa: E402


def _ws_server_send(conn: socket.socket, text: str) -> None:
    payload = text.encode("utf-8")
    n = len(payload)
    hdr = bytearray([0x81])
    if n < 126:
        hdr.append(n)
    elif n < 65536:
        hdr.append(126)
        hdr.extend(struct.pack("!H", n))
    else:
        hdr.append(127)
        hdr.extend(struct.pack("!Q", n))
    conn.sendall(bytes(hdr) + payload)


def _ws_server_recv(conn: socket.socket) -> str:
    def exact(k: int) -> bytes:
        out = b""
        while len(out) < k:
            chunk = conn.recv(k - len(out))
            if not chunk:
                raise EOFError
            out += chunk
        return out

    head = exact(2)
    masked = (head[1] & 0x80) != 0
    length = head[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", exact(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", exact(8))[0]
    mask = exact(4) if masked else b""
    payload = exact(length)
    if masked:
        payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return payload.decode("utf-8", "replace")


def _make_self_signed_tls_context(tmp_dir: Path) -> ssl.SSLContext:
    cert = tmp_dir / "cert.pem"
    key = tmp_dir / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        capture_output=True,
        check=True,
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
    return ctx


class _QuietHTTPServer(http.server.HTTPServer):
    def handle_error(self, request: object, client_address: object) -> None:
        return


class ScryptedValidationTests(unittest.TestCase):
    def test_validate_base_url(self) -> None:
        self.assertEqual(scrypted.validate_base_url("https://192.0.2.10:10443/"), "https://192.0.2.10:10443")
        self.assertEqual(scrypted.validate_base_url("HTTPS://192.0.2.10:10443/"), "https://192.0.2.10:10443")
        self.assertEqual(scrypted.validate_base_url("192.0.2.10:10443"), "https://192.0.2.10:10443")
        self.assertEqual(scrypted.validate_base_url("https://[2001:db8::1]:10443/"), "https://[2001:db8::1]:10443")
        self.assertEqual(scrypted.validate_base_url("", allow_empty=True), "")
        for bad in (
            "http://192.0.2.10:10443",
            "HTTP://192.0.2.10:10443",
            "http://127.0.0.1:10443",
            "http://scrypted.example:10443",
            "ftp://192.0.2.10",
            "https://user:pass@192.0.2.10:10443",
            "https://192.0.2.10:10443?foo=bar",
            "https://192.0.2.10:10443#frag",
            "https://192.0.2.10:10443;param",
            "https://192.0.2.10:10443 /bad",
            "https://192.0.2.10:99999",
            "javascript:alert(1)",
        ):
            with self.assertRaises(scrypted.ScryptedError) as ctx:
                scrypted.validate_base_url(bad)
            self.assertEqual(ctx.exception.code, "invalidUrl", bad)

    def test_cleartext_http_rejected_for_primary_fallback_login_and_session(self) -> None:
        # Saved/manually-edited config strips cleartext HTTP from both primary and fallback.
        normalized = scrypted.normalize_config(
            {
                "primaryUrl": "http://192.0.2.10:10443",
                "fallbackUrl": "http://scrypted.example:10443",
                "username": "admin",
            }
        )
        self.assertEqual(normalized["primaryUrl"], "")
        self.assertEqual(normalized["fallbackUrl"], "")

        normalized_fallback = scrypted.normalize_config(
            {
                "primaryUrl": "https://192.0.2.10:10443",
                "fallbackUrl": "http://scrypted.example:10443",
                "username": "admin",
            }
        )
        self.assertEqual(normalized_fallback["primaryUrl"], "https://192.0.2.10:10443")
        self.assertEqual(normalized_fallback["fallbackUrl"], "")

        # Defense-in-depth: pick_active_server rejects cleartext primary and fallback before probing.
        with mock.patch.object(scrypted, "tcp_reachable") as probe_mock:
            for bad_cfg in (
                {"primaryUrl": "http://192.0.2.10:10443", "fallbackUrl": ""},
                {"primaryUrl": "https://192.0.2.10:10443", "fallbackUrl": "http://scrypted.example:10443"},
                {"primaryUrl": "", "fallbackUrl": "http://scrypted.example:10443"},
            ):
                with self.assertRaises(scrypted.ScryptedError) as ctx:
                    scrypted.pick_active_server(bad_cfg)
                self.assertEqual(ctx.exception.code, "invalidUrl")
            probe_mock.assert_not_called()

        # login_scrypted must never transmit credentials to a cleartext HTTP endpoint.
        hits: list[bytes] = []

        class TrapHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: object) -> None:
                return

            def do_POST(self) -> None:
                hits.append(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                self.send_response(200)
                self.end_headers()

        trap = _QuietHTTPServer(("127.0.0.1", 0), TrapHandler)
        trap_port = trap.server_address[1]
        t_trap = threading.Thread(target=trap.serve_forever, daemon=True)
        t_trap.start()
        try:
            with self.assertRaises(scrypted.ScryptedError) as ctx:
                scrypted.login_scrypted(
                    f"http://127.0.0.1:{trap_port}",
                    "admin",
                    "top-secret",
                    allow_self_signed=True,
                )
            self.assertEqual(ctx.exception.code, "invalidUrl")
            self.assertEqual(hits, [])

            # open_no_redirect, ScryptedRpcClient, and fetch_snapshot_jpeg also refuse HTTP.
            with self.assertRaises(scrypted.ScryptedError) as ctx:
                scrypted.open_no_redirect(
                    Request(f"http://127.0.0.1:{trap_port}/login"),
                    allow_self_signed=True,
                    timeout=2.0,
                )
            self.assertEqual(ctx.exception.code, "invalidUrl")

            with self.assertRaises(scrypted.ScryptedError) as ctx:
                scrypted.ScryptedRpcClient(
                    f"http://127.0.0.1:{trap_port}",
                    "Bearer mock-token",
                    allow_self_signed=True,
                    timeout=2.0,
                ).connect()
            self.assertEqual(ctx.exception.code, "invalidUrl")

            with self.assertRaises(scrypted.ScryptedError) as ctx:
                scrypted.fetch_snapshot_jpeg(
                    f"http://127.0.0.1:{trap_port}",
                    "Bearer mock-token",
                    "101",
                    allow_self_signed=True,
                )
            self.assertEqual(ctx.exception.code, "invalidUrl")

            # ensure_session rejects HTTP primary/fallback before keyring lookup, and rejects HTTP cached sessions.
            with tempfile.TemporaryDirectory() as td:
                env = {
                    "XDG_CONFIG_HOME": str(Path(td) / "cfg"),
                    "XDG_RUNTIME_DIR": str(Path(td) / "run"),
                }
                with (
                    mock.patch.dict(os.environ, env, clear=False),
                    mock.patch.object(scrypted, "keyring_lookup", return_value="top-secret") as kr_mock,
                    mock.patch.object(scrypted, "login_scrypted") as login_mock,
                ):
                    for bad_cfg in (
                        {"primaryUrl": f"http://127.0.0.1:{trap_port}", "fallbackUrl": "", "username": "admin"},
                        {
                            "primaryUrl": "https://192.0.2.10:10443",
                            "fallbackUrl": f"http://127.0.0.1:{trap_port}",
                            "username": "admin",
                        },
                    ):
                        with self.assertRaises(scrypted.ScryptedError) as ctx:
                            scrypted.ensure_session(bad_cfg)
                        self.assertEqual(ctx.exception.code, "invalidUrl")
                    kr_mock.assert_not_called()
                    login_mock.assert_not_called()

                    # A tampered/stale HTTP entry in session.json must never be reused.
                    scrypted.write_private_json(
                        scrypted.session_path(),
                        {
                            "baseUrl": f"http://127.0.0.1:{trap_port}",
                            "route": "fallback",
                            "username": "admin",
                            "authorization": "Bearer stale-token",
                            "expiresAt": time.time() + 3600,
                        },
                    )
                    login_mock.return_value = ("Bearer fresh-token", time.time() + 3000)
                    with mock.patch.object(
                        scrypted,
                        "pick_active_server",
                        return_value=("https://192.0.2.10:10443", "primary"),
                    ):
                        sess = scrypted.ensure_session(
                            {
                                "primaryUrl": "https://192.0.2.10:10443",
                                "fallbackUrl": "",
                                "username": "admin",
                            }
                        )
                    self.assertEqual(sess["baseUrl"], "https://192.0.2.10:10443")
                    self.assertEqual(sess["authorization"], "Bearer fresh-token")
            self.assertEqual(hits, [])
        finally:
            trap.shutdown()
            trap.server_close()

    def test_runtime_dir_fallback_uses_private_xdg_state_not_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_home = Path(td) / "state"
            env = {"XDG_RUNTIME_DIR": "", "XDG_STATE_HOME": str(state_home)}
            with mock.patch.dict(os.environ, env, clear=False):
                rdir = scrypted.runtime_dir()
                self.assertEqual(rdir, state_home / "omarchy-scrypted" / "runtime")
                self.assertEqual(stat.S_IMODE(rdir.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(rdir.parent.stat().st_mode), 0o700)
                self.assertNotEqual(rdir.parent, Path(tempfile.gettempdir()))

            home = Path(td) / "home"
            home.mkdir()
            env_default = {"HOME": str(home), "XDG_RUNTIME_DIR": "", "XDG_STATE_HOME": ""}
            with mock.patch.dict(os.environ, env_default, clear=False):
                rdir2 = scrypted.runtime_dir()
                self.assertEqual(rdir2, home / ".local" / "state" / "omarchy-scrypted" / "runtime")
                self.assertEqual(stat.S_IMODE(rdir2.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(rdir2.parent.stat().st_mode), 0o700)

            link_base = Path(td) / "runlink"
            link_base.mkdir()
            real_target = Path(td) / "real"
            real_target.mkdir()
            (link_base / "omarchy-scrypted").symlink_to(real_target)
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(link_base)}, clear=False):
                with self.assertRaises(scrypted.ScryptedError) as ctx:
                    scrypted.runtime_dir()
                self.assertEqual(ctx.exception.code, "ioError")

    def test_safe_camera_id_blocks_traversal(self) -> None:
        self.assertEqual(scrypted.safe_camera_id("101"), "101")
        self.assertEqual(scrypted.safe_camera_id("cam_01-main:1"), "cam_01-main:1")
        for bad in ("../etc", "101/foo", "", "a b", "cam<script>", ".."):
            with self.assertRaises(scrypted.ScryptedError):
                scrypted.safe_camera_id(bad)

    def test_sanitize_text_strips_markup_and_controls(self) -> None:
        dirty = 'Front <img src="https://example.invalid/t">\nDoor\x00\u202e\x85'
        cleaned = scrypted.sanitize_text(dirty)
        self.assertNotIn("<", cleaned)
        self.assertNotIn(">", cleaned)
        self.assertNotIn("\n", cleaned)
        self.assertNotIn("\x00", cleaned)
        self.assertNotIn("\u202e", cleaned)
        self.assertNotIn("\x85", cleaned)

    def test_rewrite_rtsp_url_rewrites_loopback_and_adds_prebuffer_zero(self) -> None:
        out = scrypted.rewrite_rtsp_url(
            "rtsp://localhost:35001/abc123token",
            "https://192.0.2.10:10443",
        )
        self.assertEqual(out, "rtsp://192.0.2.10:35001/abc123token?prebuffer=0")

        preserved = scrypted.rewrite_rtsp_url(
            "rtsp://192.0.2.55:35001/abc?prebuffer=2000",
            "https://192.0.2.10:10443",
        )
        self.assertEqual(preserved, "rtsp://192.0.2.55:35001/abc?prebuffer=2000")

        self.assertEqual(scrypted.rewrite_rtsp_url("http://192.0.2.10/x", "https://192.0.2.10:10443"), "")
        self.assertEqual(scrypted.rewrite_rtsp_url("rtsp://192.0.2.10:99999/x", "https://192.0.2.10:10443"), "")
        self.assertFalse(scrypted.probe_rtsp_url("rtsp://192.0.2.10:99999/x"))

    def test_config_roundtrip_permissions_and_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_home = Path(td) / "cfg"
            omarchy_dir = cfg_home / "omarchy"
            omarchy_dir.mkdir(parents=True, mode=0o755)
            os.chmod(omarchy_dir, 0o755)
            env = {
                "XDG_CONFIG_HOME": str(cfg_home),
                "XDG_RUNTIME_DIR": str(Path(td) / "run"),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                saved = scrypted.save_config(
                    {
                        "primaryUrl": "https://192.0.2.10:10443/",
                        "fallbackUrl": "https://scrypted.example:10443",
                        "username": "admin",
                        "allowSelfSigned": True,
                        "refreshSeconds": 999,
                        "hiddenCameras": ["103", "../bad", "103"],
                        "pipSize": "invalid",
                        "pipCorner": "top-left",
                        "openWithAudio": False,
                    }
                )
                self.assertEqual(saved["refreshSeconds"], 30)
                self.assertEqual(saved["hiddenCameras"], ["103"])
                self.assertEqual(saved["pipSize"], "medium")
                self.assertEqual(saved["pipCorner"], "top-left")

                cfg_file = scrypted.config_path()
                mode = stat.S_IMODE(cfg_file.stat().st_mode)
                self.assertEqual(mode, 0o600)
                # Shared ~/.config/omarchy must keep its existing permissions.
                self.assertEqual(stat.S_IMODE(omarchy_dir.stat().st_mode), 0o755)
                rdir_mode = stat.S_IMODE(scrypted.runtime_dir().stat().st_mode)
                self.assertEqual(rdir_mode, 0o700)

    def test_save_config_supports_symlinked_omarchy_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            real_dir = Path(td) / "dotfiles-omarchy"
            real_dir.mkdir(mode=0o755)
            cfg_home = Path(td) / "cfg"
            cfg_home.mkdir(mode=0o755)
            (cfg_home / "omarchy").symlink_to(real_dir)
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(cfg_home)}, clear=False):
                scrypted.save_config({"primaryUrl": "https://192.0.2.10:10443"})
                self.assertEqual(stat.S_IMODE(scrypted.config_path().stat().st_mode), 0o600)


class ScryptedRpcMockTests(unittest.TestCase):
    def test_rpc_engineio_handshake_and_camera_extraction(self) -> None:
        """Exercise the pure-Python RFC6455 WS + Engine.IO + Scrypted RPC client over TLS."""
        with tempfile.TemporaryDirectory() as td:
            tls_ctx = _make_self_signed_tls_context(Path(td))
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]

            def server_worker() -> None:
                raw_conn, _ = srv.accept()
                conn = tls_ctx.wrap_socket(raw_conn, server_side=True)
                try:
                    raw = b""
                    while b"\r\n\r\n" not in raw:
                        raw += conn.recv(4096)
                    key = ""
                    for line in raw.decode("ascii", "replace").split("\r\n"):
                        if line.lower().startswith("sec-websocket-key:"):
                            key = line.split(":", 1)[1].strip()
                    accept = base64.b64encode(
                        hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
                    ).decode("ascii")
                    conn.sendall(
                        (
                            "HTTP/1.1 101 Switching Protocols\r\n"
                            "Upgrade: websocket\r\n"
                            "Connection: Upgrade\r\n"
                            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                        ).encode("ascii")
                    )
                    # EIO open + param getRemote
                    _ws_server_send(conn, '0{"sid":"test","upgrades":[],"pingInterval":25000,"pingTimeout":20000}')
                    _ws_server_send(conn, '4' + json.dumps({"type": "param", "id": "p1", "param": "getRemote"}))
                    r1 = json.loads(_ws_server_recv(conn)[1:])
                    fn_id = r1["result"]["__remote_proxy_id"]

                    # Call getRemote(apiProxy)
                    _ws_server_send(
                        conn,
                        '4'
                        + json.dumps(
                            {
                                "type": "apply",
                                "id": "p2",
                                "proxyId": fn_id,
                                "args": [{"__remote_proxy_id": "api_1"}, None, {"serverVersion": "1.0"}],
                            }
                        ),
                    )
                    r2 = json.loads(_ws_server_recv(conn)[1:])
                    remote_id = r2["result"]["__remote_proxy_id"]

                    # Push setSystemState with a camera (containing markup in name) + non-camera API device
                    system_state = {
                        "1": {"type": {"value": "API"}, "name": {"value": "Core"}, "interfaces": {"value": []}},
                        "101": {
                            "type": {"value": "Camera"},
                            "name": {"value": "Front Door <img src=x>"},
                            "room": {"value": "Entrance"},
                            "online": {"value": True},
                            "motionDetected": {"value": True},
                            "interfaces": {"value": ["Camera", "VideoCamera", "Settings", "MotionSensor"]},
                        },
                    }
                    _ws_server_send(
                        conn,
                        '4'
                        + json.dumps(
                            {
                                "type": "apply",
                                "id": "p3",
                                "proxyId": remote_id,
                                "method": "setSystemState",
                                "args": [system_state],
                            }
                        ),
                    )
                    _ws_server_recv(conn)  # ack setSystemState

                    # Handle getDeviceById("101") and getSettings()
                    for _ in range(2):
                        req = json.loads(_ws_server_recv(conn)[1:])
                        if req.get("method") == "getDeviceById":
                            _ws_server_send(
                                conn,
                                '4'
                                + json.dumps(
                                    {
                                        "type": "result",
                                        "id": req["id"],
                                        "result": {"__remote_proxy_id": "dev_101"},
                                    }
                                ),
                            )
                        elif req.get("method") == "getSettings":
                            _ws_server_send(
                                conn,
                                '4'
                                + json.dumps(
                                    {
                                        "type": "result",
                                        "id": req["id"],
                                        "result": [
                                            {"key": "prebuffer:detectedResolution", "value": "1920x1080 @ 1200 Kb/s"},
                                            {"key": "prebuffer:detectedCodec", "value": "h264/aac"},
                                            {
                                                "key": "prebuffer:rtspRebroadcastUrl",
                                                "value": f"rtsp://localhost:{port}/secret-stream-token",
                                            },
                                        ],
                                    }
                                ),
                            )
                finally:
                    conn.close()
                    srv.close()

            t = threading.Thread(target=server_worker, daemon=True)
            t.start()

            env = {
                "XDG_CONFIG_HOME": str(Path(td) / "cfg"),
                "XDG_RUNTIME_DIR": str(Path(td) / "run"),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                with scrypted.ScryptedRpcClient(
                    f"https://127.0.0.1:{port}",
                    "Bearer mock-token",
                    allow_self_signed=True,
                    timeout=5.0,
                ) as client:
                    cams, streams = scrypted.extract_cameras_from_rpc(
                        client,
                        f"https://127.0.0.1:{port}",
                        allow_self_signed=True,
                    )
                self.assertEqual(len(cams), 1)
                cam = cams[0]
                self.assertEqual(cam["id"], "101")
                self.assertEqual(cam["room"], "Entrance")
                self.assertNotIn("<", cam["name"])
                self.assertNotIn(">", cam["name"])
                self.assertTrue(cam["online"])
                self.assertTrue(cam["motionDetected"])
                self.assertEqual(cam["resolution"], "1920x1080 @ 1200 Kb/s")
                # Stream URL token must NEVER leak into the camera dict sent to QML stdout.
                self.assertNotIn("secret-stream-token", json.dumps(cam))
                self.assertEqual(
                    streams["101"]["rtspUrl"],
                    f"rtsp://127.0.0.1:{port}/secret-stream-token?prebuffer=0",
                )
            t.join(timeout=3)

    def test_login_and_snapshot_https_tls_and_redirect_refusal(self) -> None:
        jpeg_bytes = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 32
        redirect_hits: list[str] = []

        with tempfile.TemporaryDirectory() as td:
            tls_ctx = _make_self_signed_tls_context(Path(td))

            class TargetHandler(http.server.BaseHTTPRequestHandler):
                def log_message(self, _fmt: str, *_args: object) -> None:
                    return

                def do_GET(self) -> None:
                    redirect_hits.append(str(self.headers.get("Authorization") or ""))
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.end_headers()
                    self.wfile.write(jpeg_bytes)

                def do_POST(self) -> None:
                    redirect_hits.append("POST")
                    self.send_response(200)
                    self.end_headers()

            target_httpd = _QuietHTTPServer(("127.0.0.1", 0), TargetHandler)
            target_httpd.socket = tls_ctx.wrap_socket(target_httpd.socket, server_side=True)
            target_port = target_httpd.server_address[1]
            t_target = threading.Thread(target=target_httpd.serve_forever, daemon=True)
            t_target.start()

            class Handler(http.server.BaseHTTPRequestHandler):
                def log_message(self, _fmt: str, *_args: object) -> None:
                    return

                def do_POST(self) -> None:
                    length = int(self.headers.get("Content-Length", "0"))
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                    if self.path == "/redir/login":
                        self.send_response(302)
                        self.send_header("Location", f"https://127.0.0.1:{target_port}/steal")
                        self.end_headers()
                        return
                    if body.get("username") == "admin" and body.get("password") == "good-pw":
                        resp = json.dumps({"authorization": "Bearer https-token"}).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(resp)
                    else:
                        self.send_response(401)
                        self.end_headers()

                def do_GET(self) -> None:
                    if "/101/" in self.path:
                        self.send_response(200)
                        self.send_header("Content-Type", "image/jpeg")
                        self.end_headers()
                        self.wfile.write(jpeg_bytes)
                    elif "/redir/" in self.path:
                        self.send_response(302)
                        self.send_header("Location", f"https://127.0.0.1:{target_port}/steal")
                        self.end_headers()
                    else:
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html")
                        self.end_headers()
                        self.wfile.write(b"<html>not a jpeg</html>")

            httpd = _QuietHTTPServer(("127.0.0.1", 0), Handler)
            httpd.socket = tls_ctx.wrap_socket(httpd.socket, server_side=True)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                base = f"https://127.0.0.1:{port}"
                # HTTPS login succeeds with opt-in self-signed TLS and fails verification by default.
                auth, _exp = scrypted.login_scrypted(base, "admin", "good-pw", allow_self_signed=True)
                self.assertEqual(auth, "Bearer https-token")
                with self.assertRaises(scrypted.ScryptedError) as ctx:
                    scrypted.login_scrypted(base, "admin", "good-pw", allow_self_signed=False)
                self.assertEqual(ctx.exception.code, "tlsError")
                with self.assertRaises(scrypted.ScryptedError) as ctx:
                    scrypted.login_scrypted(f"{base}/redir", "admin", "good-pw", allow_self_signed=True)
                self.assertEqual(ctx.exception.code, "unreachable")

                # HTTPS snapshot checks JPEG magic, TLS verification, and redirect refusal.
                got = scrypted.fetch_snapshot_jpeg(base, "Bearer x", "101", allow_self_signed=True)
                self.assertEqual(got, jpeg_bytes)
                with self.assertRaises(scrypted.ScryptedError) as ctx:
                    scrypted.fetch_snapshot_jpeg(base, "Bearer x", "101", allow_self_signed=False)
                self.assertEqual(ctx.exception.code, "tlsError")
                with self.assertRaises(scrypted.ScryptedError):
                    scrypted.fetch_snapshot_jpeg(base, "Bearer x", "999", allow_self_signed=True)
                with self.assertRaises(scrypted.ScryptedError):
                    scrypted.fetch_snapshot_jpeg(base, "Bearer secret-token", "redir", allow_self_signed=True)
                self.assertEqual(redirect_hits, [])
            finally:
                httpd.shutdown()
                httpd.server_close()
                target_httpd.shutdown()
                target_httpd.server_close()

    def test_save_user_snapshot_private_mode_and_wl_copy_timeout_safe(self) -> None:
        jpeg_bytes = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 32
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()
            env = {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(home / ".config"),
                "XDG_RUNTIME_DIR": str(Path(td) / "run"),
            }
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch.object(scrypted, "ensure_session", return_value={"baseUrl": "https://192.0.2.10:10443", "authorization": "Bearer t"}),
                mock.patch.object(scrypted, "fetch_snapshot_jpeg", return_value=jpeg_bytes),
                mock.patch.object(scrypted.shutil, "which", return_value="/usr/bin/wl-copy"),
                mock.patch.object(scrypted.subprocess, "run", side_effect=subprocess.TimeoutExpired(["wl-copy"], 4)),
            ):
                res = scrypted.save_user_snapshot({}, "101")
                self.assertEqual(res["status"], "saved")
                self.assertFalse(res["copied"])
                saved = Path(res["path"])
                self.assertTrue(saved.is_file())
                self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)


class PipLayoutAndSecurityTests(unittest.TestCase):
    def test_mpv_argv_contains_no_stream_url_and_matches_omarchy_pip_title(self) -> None:
        argv = pip_mod.build_mpv_argv(
            "Picture-in-Picture",
            Path("/run/user/1000/omarchy-scrypted/pips/101.sock"),
            muted=True,
            reconnect_script=REPO_ROOT / "mpv-reconnect.lua",
            media_title="Front Door",
            mode="rtsp",
        )
        joined = " ".join(argv)
        self.assertIn("--no-config", argv)
        self.assertIn("--title=Picture-in-Picture", argv)
        self.assertIn("--force-media-title=Front Door", argv)
        self.assertIn("--auto-window-resize=no", argv)
        self.assertIn("--mute=yes", argv)
        self.assertIn("--aid=no", argv)
        self.assertIn("--no-osc", argv)
        self.assertIn("--load-context-menu=no", argv)
        self.assertIn("--load-scripts=no", argv)
        self.assertIn("--vo=dmabuf-wayland,gpu-next,wlshm", argv)
        self.assertIn("--idle=yes", argv)
        self.assertNotIn("rtsp://", joined)
        self.assertNotIn("http://", joined)
        self.assertNotIn("https://", joined)

        snap_argv = pip_mod.build_mpv_argv(
            "Picture-in-Picture",
            Path("/run/user/1000/omarchy-scrypted/pips/101.sock"),
            muted=False,
            reconnect_script=None,
            mode="snapshot",
        )
        self.assertIn("--vo=wlshm,gpu-next", snap_argv)
        self.assertIn("--hwdec=no", snap_argv)
        self.assertIn("--aid=auto", snap_argv)

    def test_multi_pip_layout_stacks_without_overlap_across_corners(self) -> None:
        monitor = {"x": 0, "y": 0, "width": 3440, "height": 1440, "scale": 1.0, "reserved": [0, 32, 0, 0]}
        for corner in scrypted.VALID_CORNERS:
            slots = pip_mod.compute_pip_layout(monitor, 4, size_key="medium", corner=corner)
            self.assertEqual(len(slots), 4)
            # Verify all windows stay inside the monitor work area and never overlap.
            for idx, (x, y, w, h) in enumerate(slots):
                self.assertEqual((w, h), (600, 338))
                self.assertGreaterEqual(x, 24)
                self.assertGreaterEqual(y, 32 + 24)
                self.assertLessEqual(x + w, 3440 - 24)
                self.assertLessEqual(y + h, 1440 - 24)
                for jdx, (x2, y2, w2, h2) in enumerate(slots):
                    if idx == jdx:
                        continue
                    overlaps = not (x + w <= x2 or x2 + w2 <= x or y + h <= y2 or y2 + h2 <= y)
                    self.assertFalse(overlaps, f"slots {idx} and {jdx} overlap for {corner}: {slots}")

    def test_mpv_ipc_roundtrip_over_unix_socket(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sock_path = Path(td) / "test.sock"
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(sock_path))
            srv.listen(1)
            received: list[dict[str, object]] = []

            def responder() -> None:
                conn, _ = srv.accept()
                try:
                    data = conn.recv(4096).decode("utf-8").strip()
                    received.append(json.loads(data))
                    conn.sendall(b'{"data":true,"request_id":0,"error":"success"}\n')
                finally:
                    conn.close()
                    srv.close()

            t = threading.Thread(target=responder, daemon=True)
            t.start()
            resp = pip_mod.mpv_ipc(sock_path, ["get_property", "mute"])
            t.join(timeout=2)
            self.assertEqual(resp, {"data": True, "request_id": 0, "error": "success"})
            self.assertEqual(received[0]["command"], ["get_property", "mute"])


if __name__ == "__main__":
    unittest.main()
