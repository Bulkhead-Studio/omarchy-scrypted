#!/usr/bin/env python3
"""Multi-window floating Picture-in-Picture manager powered by mpv.

Each camera PiP runs in its own isolated `mpv` process so network drops or
decoder errors can never stall `omarchy-shell`. Stream URLs are delivered over
a private mode-0600 UNIX IPC socket (`loadfile`), never in `/proc/*/cmdline`.
Window titles include `Picture-in-Picture` so Omarchy's built-in Hyprland PiP
rules float, pin, lock aspect ratio, and remove chrome automatically.
"""

from __future__ import annotations

import http.server
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import scrypted

PIP_SIZES: dict[str, tuple[int, int]] = {
    "small": (426, 240),
    "medium": (600, 338),
    "large": (800, 450),
}
PIP_APP_ID = "omarchy-scrypted-pip"
MAX_PIPS = 6
IPC_TIMEOUT_SECONDS = 0.25


def pips_dir() -> Path:
    target = scrypted.runtime_dir() / "pips"
    scrypted.ensure_private_dir(target)
    return target


def pip_meta_path(camera_id: str) -> Path:
    return pips_dir() / f"{scrypted.safe_camera_id(camera_id)}.json"


def pip_socket_path(camera_id: str) -> Path:
    return pips_dir() / f"{scrypted.safe_camera_id(camera_id)}.sock"


def pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # Guard against zombie processes left before reaping.
    stat_path = Path(f"/proc/{pid}/stat")
    try:
        stat_text = stat_path.read_text(encoding="ascii", errors="replace")
        rparen = stat_text.rfind(")")
        if rparen != -1:
            state = stat_text[rparen + 2 : rparen + 3]
            if state == "Z":
                return False
    except OSError:
        pass
    return True


def _matches_expected_process(pid: int) -> bool:
    """Guard against signaling an unrelated recycled PID."""
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    args = [part.decode("utf-8", "replace") for part in cmdline.split(b"\x00") if part]
    if not args:
        return False
    exe = Path(args[0]).name
    if exe == "mpv":
        return any("omarchy-scrypted" in a for a in args)
    if exe.startswith("python"):
        return any("pip.py" in a for a in args)
    return False


def terminate_pid(pid: int) -> None:
    if pid_alive(pid) and _matches_expected_process(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def mpv_ipc(sock_path: Path, command: list[Any], *, timeout: float = IPC_TIMEOUT_SECONDS) -> dict[str, Any] | None:
    if not sock_path.exists():
        return None
    payload = (json.dumps({"command": command}, separators=(",", ":")) + "\n").encode("utf-8")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(sock_path))
        sock.sendall(payload)
        buf = b""
        while b"\n" not in buf and len(buf) < 65536:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        if not buf:
            return None
        for line in buf.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if not line:
                continue
            parsed = json.loads(line)
            if isinstance(parsed, dict) and "error" in parsed:
                return parsed
        return None
    except (OSError, json.JSONDecodeError):
        return None
    finally:
        sock.close()


def cleanup_pip_entry(meta_file: Path, data: dict[str, Any] | None = None) -> None:
    if data:
        bridge_pid = data.get("bridgePid")
        if isinstance(bridge_pid, int) and bridge_pid > 1:
            terminate_pid(bridge_pid)
        sock_raw = data.get("socket")
        if isinstance(sock_raw, str) and sock_raw:
            try:
                Path(sock_raw).unlink(missing_ok=True)
            except OSError:
                pass
    try:
        meta_file.unlink(missing_ok=True)
    except OSError:
        pass


def list_live_pips(*, query_ipc: bool = True) -> list[dict[str, Any]]:
    folder = pips_dir()
    live: list[dict[str, Any]] = []
    for meta_file in sorted(folder.glob("*.json")):
        if meta_file.is_symlink():
            continue
        data = scrypted.read_json_file(meta_file, None)
        if not isinstance(data, dict):
            cleanup_pip_entry(meta_file)
            continue
        pid = data.get("pid")
        if not isinstance(pid, int) or not pid_alive(pid):
            cleanup_pip_entry(meta_file, data)
            continue
        sock_path = Path(str(data.get("socket") or ""))
        muted = bool(data.get("muted", True))
        paused = False
        if query_ipc:
            mute_resp = mpv_ipc(sock_path, ["get_property", "mute"])
            if mute_resp and mute_resp.get("error") == "success":
                muted = bool(mute_resp.get("data", muted))
                data["muted"] = muted
            pause_resp = mpv_ipc(sock_path, ["get_property", "pause"])
            if pause_resp and pause_resp.get("error") == "success":
                paused = bool(pause_resp.get("data", False))
        live.append(
            {
                "id": str(data.get("id") or meta_file.stem),
                "name": scrypted.sanitize_text(data.get("name") or meta_file.stem),
                "pid": pid,
                "mode": str(data.get("mode") or "rtsp"),
                "muted": muted,
                "paused": paused,
                "order": int(data.get("order") or 0),
                "_socket": str(sock_path),
                "_bridgePid": int(data.get("bridgePid") or 0),
            }
        )
    live.sort(key=lambda item: (item["order"], item["id"]))
    return live


def public_pips(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": e["id"],
            "name": e["name"],
            "pid": e["pid"],
            "mode": e["mode"],
            "muted": e["muted"],
            "paused": e["paused"],
        }
        for e in entries
    ]


def compute_pip_layout(
    monitor: dict[str, Any],
    count: int,
    size_key: str = "medium",
    corner: str = "bottom-right",
    *,
    margin: int = 24,
    gap: int = 14,
) -> list[tuple[int, int, int, int]]:
    """Compute non-overlapping (x, y, w, h) slots for `count` PiP windows."""
    if count <= 0:
        return []
    scale = float(monitor.get("scale") or 1.0)
    if scale <= 0:
        scale = 1.0
    mon_x = int(monitor.get("x") or 0)
    mon_y = int(monitor.get("y") or 0)
    mon_w = int(round(float(monitor.get("width") or 1920) / scale))
    mon_h = int(round(float(monitor.get("height") or 1080) / scale))
    reserved = monitor.get("reserved") or [0, 0, 0, 0]
    res_l = int(reserved[0]) if len(reserved) > 0 else 0
    res_t = int(reserved[1]) if len(reserved) > 1 else 0
    res_r = int(reserved[2]) if len(reserved) > 2 else 0
    res_b = int(reserved[3]) if len(reserved) > 3 else 0

    work_x = mon_x + res_l + margin
    work_y = mon_y + res_t + margin
    work_w = max(320, mon_w - res_l - res_r - 2 * margin)
    work_h = max(200, mon_h - res_t - res_b - 2 * margin)

    base_w, base_h = PIP_SIZES.get(size_key, PIP_SIZES["medium"])
    win_w = min(base_w, work_w)
    win_h = max(180, int(round(win_w * 9 / 16)))
    if win_h > work_h:
        win_h = work_h
        win_w = max(240, int(round(win_h * 16 / 9)))

    per_col = max(1, (work_h + gap) // (win_h + gap))
    from_right = "right" in corner
    from_bottom = "bottom" in corner

    slots: list[tuple[int, int, int, int]] = []
    for idx in range(count):
        col = idx // per_col
        row = idx % per_col
        if from_right:
            x = work_x + work_w - win_w - col * (win_w + gap)
            x = max(work_x, x)
        else:
            x = work_x + col * (win_w + gap)
            x = min(work_x + work_w - win_w, x)
        if from_bottom:
            y = work_y + work_h - win_h - row * (win_h + gap)
            y = max(work_y, y)
        else:
            y = work_y + row * (win_h + gap)
            y = min(work_y + work_h - win_h, y)
        slots.append((x, y, win_w, win_h))
    return slots


def hyprctl_json(args: list[str]) -> Any:
    if not shutil.which("hyprctl"):
        return None
    try:
        res = subprocess.run(
            ["hyprctl", "-j", *args],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        return json.loads(res.stdout)
    except (OSError, json.JSONDecodeError, subprocess.TimeoutExpired):
        return None


def reflow_pips(cfg: dict[str, Any], live: list[dict[str, Any]] | None = None) -> None:
    entries = live if live is not None else list_live_pips()
    if not entries or not shutil.which("hyprctl"):
        return
    monitors = hyprctl_json(["monitors"])
    clients = hyprctl_json(["clients"])
    if not isinstance(monitors, list) or not monitors or not isinstance(clients, list):
        return

    target_mon = next((m for m in monitors if isinstance(m, dict) and m.get("focused")), monitors[0])
    by_pid: dict[int, dict[str, Any]] = {}
    for client in clients:
        if not isinstance(client, dict):
            continue
        pid = client.get("pid")
        addr = client.get("address")
        if isinstance(pid, int) and isinstance(addr, str) and addr:
            by_pid[pid] = client

    matched = [e for e in entries if e["pid"] in by_pid]
    if not matched:
        return

    slots = compute_pip_layout(
        target_mon,
        len(matched),
        size_key=str(cfg.get("pipSize") or "medium"),
        corner=str(cfg.get("pipCorner") or "bottom-right"),
    )
    lua_batch: list[str] = []
    legacy_batch: list[str] = []
    for entry, (x, y, w, h) in zip(matched, slots):
        client = by_pid[entry["pid"]]
        addr = str(client["address"])
        win = f"address:{addr}"
        tags = client.get("tags") or []
        if not any(str(t).rstrip("*") == "pip" for t in tags):
            lua_batch.append(f'dispatch hl.dsp.window.tag({{ window = "{win}", tag = "+pip" }})')
            legacy_batch.append(f"dispatch tagwindow +pip {win}")
        if not client.get("floating"):
            lua_batch.append(f'dispatch hl.dsp.window.float({{ window = "{win}", action = "on" }})')
            legacy_batch.append(f"dispatch setfloating {win}")
        if not client.get("pinned"):
            lua_batch.append(f'dispatch hl.dsp.window.pin({{ window = "{win}" }})')
            legacy_batch.append(f"dispatch pin {win}")
        lua_batch.append(
            f'dispatch hl.dsp.window.resize({{ window = "{win}", x = {w}, y = {h}, relative = false }})'
        )
        lua_batch.append(
            f'dispatch hl.dsp.window.move({{ window = "{win}", x = {x}, y = {y}, relative = false }})'
        )
        legacy_batch.append(f"dispatch resizewindowpixel exact {w} {h},{win}")
        legacy_batch.append(f"dispatch movewindowpixel exact {x} {y},{win}")

    if lua_batch:
        try:
            res = subprocess.run(
                ["hyprctl", "--batch", " ; ".join(lua_batch)],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
            lua_ok = res.returncode == 0 and len(lines) == len(lua_batch) and all(ln == "ok" for ln in lines)
            if not lua_ok and legacy_batch:
                subprocess.run(
                    ["hyprctl", "--batch", " ; ".join(legacy_batch)],
                    capture_output=True,
                    text=True,
                    timeout=2,
                    check=False,
                )
        except (OSError, subprocess.TimeoutExpired):
            pass


def start_mjpeg_bridge(camera_id: str) -> tuple[int, str]:
    """Start a localhost-only MJPEG snapshot relay for off-LAN/Tailscale PiP."""
    script_path = Path(__file__).resolve()
    proc = subprocess.Popen(
        [sys.executable, "-B", str(script_path), "_mjpeg-bridge", camera_id],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        text=True,
    )
    assert proc.stdout is not None
    deadline = time.monotonic() + 3.0
    line = ""
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if line:
            break
        if proc.poll() is not None:
            break
        time.sleep(0.05)
    proc.stdout.close()
    if not line:
        terminate_pid(proc.pid)
        raise scrypted.ScryptedError("pipFailed", "Could not start snapshot bridge.")
    info = json.loads(line)
    port = int(info["port"])
    token = str(info["token"])
    return proc.pid, f"http://127.0.0.1:{port}/{token}.mjpg"


def run_mjpeg_bridge(camera_id: str) -> int:
    """Serve refreshed Scrypted snapshots as a localhost-only MJPEG stream."""
    cid = scrypted.safe_camera_id(camera_id)
    cfg = scrypted.load_config()
    allow_self_signed = bool(cfg.get("allowSelfSigned", False))
    token = secrets.token_urlsafe(18)
    expected_path = f"/{token}.mjpg"

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path != expected_path:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                while True:
                    try:
                        session = scrypted.ensure_session(cfg)
                        data = scrypted.fetch_snapshot_jpeg(
                            session["baseUrl"],
                            session["authorization"],
                            cid,
                            width=960,
                            allow_self_signed=allow_self_signed,
                            timeout=6.0,
                        )
                    except scrypted.ScryptedError as exc:
                        if exc.code == "authFailed":
                            try:
                                session = scrypted.ensure_session(cfg, force_refresh=True)
                                data = scrypted.fetch_snapshot_jpeg(
                                    session["baseUrl"],
                                    session["authorization"],
                                    cid,
                                    width=960,
                                    allow_self_signed=allow_self_signed,
                                    timeout=6.0,
                                )
                            except scrypted.ScryptedError:
                                time.sleep(1.5)
                                continue
                        else:
                            time.sleep(1.5)
                            continue
                    part = (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(data)}\r\n\r\n".encode("ascii")
                        + data
                        + b"\r\n"
                    )
                    self.wfile.write(part)
                    self.wfile.flush()
                    time.sleep(0.65)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                # Single-use bridge: exit as soon as the paired mpv disconnects.
                os._exit(0)

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = 15.0
    port = server.server_address[1]
    sys.stdout.write(json.dumps({"port": port, "token": token}) + "\n")
    sys.stdout.flush()
    # Handle one client connection (or exit if mpv never connects within 15s).
    server.handle_request()
    return 0


def build_mpv_argv(
    title: str,
    sock_path: Path,
    *,
    muted: bool,
    reconnect_script: Path | None,
    media_title: str = "",
    mode: str = "rtsp",
) -> list[str]:
    argv = [
        "mpv",
        "--no-config",
        f"--title={title}",
        f"--wayland-app-id={PIP_APP_ID}",
        "--profile=low-latency",
        "--untimed",
        "--cache=no",
        "--demuxer-max-bytes=1MiB",
        "--demuxer-max-back-bytes=128KiB",
        "--demuxer-lavf-o=rtsp_transport=tcp",
        "--vd-lavc-threads=1",
        "--ad-lavc-threads=1",
        "--no-sub",
        "--no-ytdl",
        "--no-resume-playback",
        "--no-osc",
        "--load-scripts=no",
        "--no-terminal",
        "--force-window=immediate",
        "--auto-window-resize=no",
        "--keep-open=yes",
        "--idle=yes",
        "--osd-level=1",
        "--volume=80",
        f"--mute={'yes' if muted else 'no'}",
        f"--aid={'no' if muted else 'auto'}",
        f"--input-ipc-server={sock_path}",
    ]
    if mode == "snapshot":
        # Remote MJPEG stills need zero GPU/VRAM allocation.
        argv.extend(["--vo=wlshm,gpu-next", "--hwdec=no", "--sws-scaler=fast-bilinear"])
    else:
        # Prefer zero-copy Wayland DMA-BUF + VA-API, falling back cleanly on NVIDIA or software.
        argv.extend(["--vo=dmabuf-wayland,gpu-next,wlshm", "--hwdec=vaapi,auto-safe"])
    if media_title:
        argv.append(f"--force-media-title={media_title}")
    if reconnect_script and reconnect_script.is_file():
        argv.append(f"--script={reconnect_script}")
    return argv


def open_pip(cfg: dict[str, Any], camera_id: str) -> dict[str, Any]:
    cid = scrypted.safe_camera_id(camera_id)
    if not scrypted.mpv_available():
        raise scrypted.ScryptedError("mpvMissing", "Install mpv to open floating PiP windows.")

    live = list_live_pips()
    existing = next((p for p in live if p["id"] == cid), None)
    if existing:
        reflow_pips(cfg, live)
        return {"status": "ok", "opened": cid, "alreadyOpen": True, "pips": public_pips(live)}

    if len(live) >= MAX_PIPS:
        raise scrypted.ScryptedError("pipLimit", f"Maximum of {MAX_PIPS} PiP windows reached.")

    streams = scrypted.read_json_file(scrypted.streams_path(), {})
    stream = streams.get(cid) if isinstance(streams, dict) else None
    if not isinstance(stream, dict):
        scrypted.discover_cameras(cfg)
        streams = scrypted.read_json_file(scrypted.streams_path(), {})
        stream = streams.get(cid) if isinstance(streams, dict) else None
    if not isinstance(stream, dict):
        raise scrypted.ScryptedError("invalidCamera", "Camera not found in Scrypted.")

    cam_name = scrypted.sanitize_text(stream.get("name") or f"Camera {cid}", max_len=64)
    rtsp_url = str(stream.get("rtspUrl") or "")
    rtsp_reachable = bool(stream.get("rtspReachable"))
    if rtsp_url and not rtsp_reachable:
        # Re-probe quickly in case network changed from remote back to LAN.
        rtsp_reachable = scrypted.probe_rtsp_url(rtsp_url)

    bridge_pid = 0
    if rtsp_url and rtsp_reachable:
        stream_url = rtsp_url
        mode = "rtsp"
        reconnect_script: Path | None = Path(__file__).resolve().parent / "mpv-reconnect.lua"
    else:
        bridge_pid, stream_url = start_mjpeg_bridge(cid)
        mode = "snapshot"
        reconnect_script = None

    sock_path = pip_socket_path(cid)
    try:
        sock_path.unlink(missing_ok=True)
    except OSError:
        pass

    muted = not bool(cfg.get("openWithAudio", False))
    # Exact title matches Omarchy's built-in pip.lua rule from frame 1 (float, pin, borderless,
    # aspect-locked, no hyprbar); --force-media-title displays the camera name inside mpv's OSC.
    title = "Picture-in-Picture"
    argv = build_mpv_argv(
        title,
        sock_path,
        muted=muted,
        reconnect_script=reconnect_script,
        media_title=cam_name,
        mode=mode,
    )

    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    # Wait for mpv UNIX IPC socket, then pass stream URL over IPC (never in argv).
    deadline = time.monotonic() + 2.5
    loaded = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        if sock_path.exists():
            try:
                os.chmod(sock_path, 0o600)
            except OSError:
                pass
            resp = mpv_ipc(sock_path, ["loadfile", stream_url, "replace"], timeout=0.5)
            if resp and resp.get("error") == "success":
                loaded = True
                break
        time.sleep(0.05)

    if not loaded:
        terminate_pid(proc.pid)
        if bridge_pid:
            terminate_pid(bridge_pid)
        try:
            sock_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise scrypted.ScryptedError("pipFailed", "Could not start mpv PiP stream.")

    next_order = max((e["order"] for e in live), default=0) + 1
    scrypted.write_private_json(
        pip_meta_path(cid),
        {
            "id": cid,
            "name": cam_name,
            "pid": proc.pid,
            "socket": str(sock_path),
            "bridgePid": bridge_pid,
            "mode": mode,
            "muted": muted,
            "order": next_order,
        },
    )

    # Wait briefly for Hyprland to map the window so reflow positions it immediately.
    if shutil.which("hyprctl"):
        map_deadline = time.monotonic() + 1.4
        while time.monotonic() < map_deadline:
            clients = hyprctl_json(["clients"]) or []
            if any(isinstance(c, dict) and c.get("pid") == proc.pid for c in clients):
                break
            time.sleep(0.08)
    updated = list_live_pips()
    reflow_pips(cfg, updated)
    return {"status": "ok", "opened": cid, "mode": mode, "pips": public_pips(updated)}


def close_pip(cfg: dict[str, Any], camera_id: str) -> dict[str, Any]:
    cid = scrypted.safe_camera_id(camera_id)
    meta_file = pip_meta_path(cid)
    data = scrypted.read_json_file(meta_file, None)
    if isinstance(data, dict):
        sock_path = Path(str(data.get("socket") or ""))
        resp = mpv_ipc(sock_path, ["quit"])
        pid = data.get("pid")
        if isinstance(pid, int) and (not resp or resp.get("error") != "success"):
            terminate_pid(pid)
        cleanup_pip_entry(meta_file, data)
        # Brief wait for process teardown before reflowing remaining PiPs.
        if isinstance(pid, int):
            deadline = time.monotonic() + 0.6
            while time.monotonic() < deadline and pid_alive(pid):
                time.sleep(0.04)
    updated = list_live_pips()
    reflow_pips(cfg, updated)
    return {"status": "ok", "closed": cid, "pips": public_pips(updated)}


def close_all_pips(cfg: dict[str, Any]) -> dict[str, Any]:
    live = list_live_pips()
    for entry in live:
        meta_file = pip_meta_path(entry["id"])
        data = scrypted.read_json_file(meta_file, None)
        sock_path = Path(entry["_socket"])
        resp = mpv_ipc(sock_path, ["quit"])
        if not resp or resp.get("error") != "success":
            terminate_pid(entry["pid"])
        cleanup_pip_entry(meta_file, data if isinstance(data, dict) else {"bridgePid": entry["_bridgePid"], "socket": entry["_socket"]})
    return {"status": "ok", "pips": []}


def set_mute(camera_id: str, mode: str = "toggle") -> dict[str, Any]:
    cid = scrypted.safe_camera_id(camera_id)
    live = list_live_pips()
    entry = next((p for p in live if p["id"] == cid), None)
    if not entry:
        return {"status": "ok", "pips": public_pips(live)}
    sock_path = Path(entry["_socket"])
    if mode == "on":
        target = True
    elif mode == "off":
        target = False
    else:
        target = not entry["muted"]
    if target:
        mpv_ipc(sock_path, ["set_property", "mute", True])
        mpv_ipc(sock_path, ["set_property", "aid", "no"])
    else:
        mpv_ipc(sock_path, ["set_property", "aid", "auto"])
        mpv_ipc(sock_path, ["set_property", "mute", False])
    entry["muted"] = target
    meta_file = pip_meta_path(cid)
    data = scrypted.read_json_file(meta_file, None)
    if isinstance(data, dict):
        data["muted"] = target
        scrypted.write_private_json(meta_file, data)
    return {"status": "ok", "muted": target, "pips": public_pips(live)}


def toggle_fullscreen(camera_id: str) -> dict[str, Any]:
    cid = scrypted.safe_camera_id(camera_id)
    live = list_live_pips()
    entry = next((p for p in live if p["id"] == cid), None)
    if entry:
        mpv_ipc(Path(entry["_socket"]), ["cycle", "fullscreen"])
    return {"status": "ok", "pips": public_pips(live)}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    action = args[0] if args else "status"
    try:
        if action == "_mjpeg-bridge":
            if len(args) < 2:
                return 2
            return run_mjpeg_bridge(args[1])

        cfg = scrypted.load_config()
        if action == "status":
            quick = "--quick" in args[1:]
            return scrypted.emit({"status": "ok", "pips": public_pips(list_live_pips(query_ipc=not quick))})
        if action == "open":
            if len(args) < 2:
                raise scrypted.ScryptedError("invalidCamera", "Camera ID is required.")
            return scrypted.emit(open_pip(cfg, args[1]))
        if action == "toggle":
            if len(args) < 2:
                raise scrypted.ScryptedError("invalidCamera", "Camera ID is required.")
            cid = scrypted.safe_camera_id(args[1])
            live = list_live_pips()
            if any(p["id"] == cid for p in live):
                return scrypted.emit(close_pip(cfg, cid))
            return scrypted.emit(open_pip(cfg, cid))
        if action == "close":
            if len(args) < 2:
                raise scrypted.ScryptedError("invalidCamera", "Camera ID is required.")
            return scrypted.emit(close_pip(cfg, args[1]))
        if action == "close-all":
            return scrypted.emit(close_all_pips(cfg))
        if action == "mute":
            if len(args) < 2:
                raise scrypted.ScryptedError("invalidCamera", "Camera ID is required.")
            mode = args[2] if len(args) > 2 else "toggle"
            return scrypted.emit(set_mute(args[1], mode))
        if action == "fullscreen":
            if len(args) < 2:
                raise scrypted.ScryptedError("invalidCamera", "Camera ID is required.")
            return scrypted.emit(toggle_fullscreen(args[1]))
        if action == "reflow":
            live = list_live_pips()
            reflow_pips(cfg, live)
            return scrypted.emit({"status": "ok", "pips": public_pips(live)})
        raise scrypted.ScryptedError("unknownAction", f"Unknown action: {action}")
    except scrypted.ScryptedError as exc:
        return scrypted.emit({"status": exc.code, "error": exc.detail})
    except Exception:
        return scrypted.emit({"status": "error", "error": "Unexpected error in PiP manager."})


if __name__ == "__main__":
    raise SystemExit(main())
