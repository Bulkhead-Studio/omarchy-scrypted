# Security

Use [private vulnerability reporting](https://github.com/Bulkhead-Studio/omarchy-scrypted/security/advisories/new) for sensitive reports. Omit Scrypted server addresses, camera streams, session tokens, and desktop captures.

## Trust boundary and handling

Omarchy loads shell plugins unsandboxed inside `omarchy-shell`. Review [BarWidget.qml](BarWidget.qml), [scrypted.py](scrypted.py), and [pip.py](pip.py) before enabling or updating.

- **Credentials:** Your Scrypted password is sent to `scrypted.py` over stdin and stored in the system keyring (`secret-tool`, `service=omarchy-scrypted`). `~/.config/omarchy/scrypted.json` stores only server URLs, username, and UI preferences (mode `0600`).
- **Stream URLs and tokens:** Scrypted bearer tokens and RTSP rebroadcast URLs are kept in mode-`0600` files inside `$XDG_RUNTIME_DIR/omarchy-scrypted` (mode `0700`, tmpfs) and are never printed to QML logs or passed on `mpv`'s command line (`loadfile` runs over a mode-`0600` UNIX IPC socket).
- **TLS verification:** HTTPS certificates are verified by default. **Allow self-signed HTTPS certificate** is opt-in for local Scrypted instances using Scrypted's default self-signed certificate on port `10443`; enable it only for servers you control on a trusted LAN or tailnet.
- **Untrusted server text:** All plugin-owned `Text` elements enforce `Text.PlainText`, and dynamic text passed into shared tooltip sinks is stripped of control characters and markup tags before display.
- **Network bounds:** HTTP responses, WebSocket frames, JPEG snapshots, and camera counts are size- and time-bounded. Periodic thumbnail refreshes run only while the panel is open and can be turned off in Settings.
