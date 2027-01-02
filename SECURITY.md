# Security

Use [private vulnerability reporting](https://github.com/Bulkhead-Studio/omarchy-scrypted/security/advisories/new) for sensitive reports. Omit Scrypted server addresses, camera streams, session tokens, and desktop captures.

## Trust boundary and handling

Omarchy loads shell plugins unsandboxed inside `omarchy-shell`. Review [Service.qml](qml/Service.qml), [BarWidget.qml](qml/BarWidget.qml), [scrypted.py](scrypted.py), and [pip.py](pip.py) before enabling or updating.

- **Credentials:** Your Scrypted password is sent to `scrypted.py` over stdin and stored in the system keyring (`secret-tool`, `service=omarchy-scrypted`). `~/.config/omarchy/scrypted.json` stores only server URLs, username, and UI preferences (mode `0600`).
- **Stream URLs and tokens:** Scrypted bearer tokens and RTSP rebroadcast URLs are kept in mode-`0600` files inside `$XDG_RUNTIME_DIR/omarchy-scrypted` (falling back to `${XDG_STATE_HOME:-~/.local/state}/omarchy-scrypted/runtime` when `XDG_RUNTIME_DIR` is unset; both mode `0700`) and are never printed to QML logs or passed on `mpv`'s command line (`loadfile` runs over a mode-`0600` UNIX IPC socket).
- **TLS verification:** Only `https://` Scrypted server URLs are accepted; cleartext `http://` URLs are rejected for both primary and fallback endpoints. HTTPS certificates are verified by default. **Allow self-signed HTTPS certificate** is opt-in for local Scrypted instances using Scrypted's default self-signed certificate on port `10443`; enable it only for servers you control on a trusted LAN or tailnet.
- **Untrusted server text:** All plugin-owned `Text` elements enforce `Text.PlainText`, and dynamic text passed into shared tooltip sinks is stripped of control characters and markup tags before display.
- **Network bounds:** HTTP responses, WebSocket frames, JPEG snapshots, and camera counts are size- and time-bounded. Periodic thumbnail refreshes run only while a camera view is open in Scrypted or Home. Turn them off in Scrypted Settings.
- **Camera IPC.** Local callers can read visible camera IDs, labels, rooms, resolutions, online and pin states, thumbnail timestamps and PiP status via `studio.bulkhead.scrypted.cameras`. They can request a refresh or open PiP for a visible online ID. The inventory excludes credentials, stream URLs, file paths and hidden camera entries. Hiding a camera changes its visibility in the grid. It does not restrict local access through existing shortcut commands.
