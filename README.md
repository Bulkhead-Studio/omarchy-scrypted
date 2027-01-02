<p align="center">
  <img src="assets/omarchy-scrypted-banner.svg" width="820" alt="Omarchy Scrypted — Scrypted cameras in the Omarchy bar with multi-window floating PiP" />
</p>

<p align="center">
  <a href="https://omarchy.org/"><img src="https://img.shields.io/badge/Omarchy-4.6+-4cc9f0?style=flat-square&labelColor=101116" alt="Omarchy 4.6+" /></a>
  <a href="scripts/check-invariants.py"><img src="https://img.shields.io/badge/Checks-Self--Tested-3f9972?style=flat-square&labelColor=101116" alt="Self-tested invariants" /></a>
  <a href="SECURITY.md"><img src="https://img.shields.io/badge/Security-SECURITY.md-3f9972?style=flat-square&labelColor=101116" alt="Security policy" /></a>
  <a href="DECISIONS.md"><img src="https://img.shields.io/badge/Decisions-DECISIONS.md-efe9df?style=flat-square&labelColor=101116" alt="Design decisions" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-efe9df?style=flat-square&labelColor=101116" alt="MIT License" /></a>
</p>

---

Watch your **Scrypted** cameras straight from the Omarchy bar and pop any number of them into pinned, floating **Picture-in-Picture** windows powered by `mpv`.

Click the CCTV icon to open a live thumbnail grid of your Scrypted cameras. Click any camera to enlarge it inside the panel, or click the PiP button to float it across every workspace — muted by default, auto-stacked in your chosen corner, with one-click audio toggle and full crash isolation from `omarchy-shell`.

## Start here

| Goal | Action |
| --- | --- |
| Connect Scrypted | Click the bar icon, enter your HTTPS Scrypted URL (for example `https://192.0.2.10:10443`), optional HTTPS remote fallback URL, and Scrypted login. |
| Watch from the tray | Open the panel for a 2-column thumbnail grid refreshing only while open. Click any tile (or press `1`–`9`) for the large single-camera view. |
| Float multi-PiP | Click the PiP icon on one or more cameras (or press `P` in focus view). Windows float, pin across workspaces, start muted, and stack automatically without overlapping. |
| Toggle PiP audio | Click the speaker icon on any active camera tile or in focus view (or press `M`). |
| Save a snapshot | Click the camera icon in focus view to save a high-resolution JPEG to `~/Pictures/Scrypted`, and copy it to the clipboard when `wl-copy` is available. |
| Manage cameras | Open **Settings** to pin favorites or hide cameras. Expand the hidden camera count to show them again. |
| Adjust PiP | Choose **Window size** and **Corner** in **Settings**. Open PiP windows move and resize immediately. |
| Change the connection | Open **Settings → Server connection**. The sign-in form opens automatically if no login is saved. |

## Install

```sh
omarchy plugin add https://github.com/Bulkhead-Studio/omarchy-scrypted.git --enable
```

[Bulkhead Studio](https://github.com/Bulkhead-Studio) maintains Omarchy Scrypted under plugin ID `studio.bulkhead.scrypted`.

### Dependencies

You need a Scrypted server you can sign in to, plus these on the desktop. Nothing is downloaded or built when the plugin is added.

| Dependency | Needed for |
| --- | --- |
| Omarchy 4 (4.6 or newer) | Quickshell plugin system and the shell components the panel is built on |
| Python 3.11+ | Discovery, snapshots, and PiP control (standard library only) |
| `mpv` | Floating Picture-in-Picture windows |
| `secret-tool` (libsecret) | Storing the Scrypted password in your system keyring |
| `hyprctl` (Hyprland) | Sizing, placing, and stacking PiP windows |
| `wl-copy` (wl-clipboard) | Optional: copying saved snapshots to the clipboard |

On the Scrypted server, thumbnails use the `@scrypted/snapshot` plugin and direct LAN streams use `@scrypted/prebuffer-mixin`.

## Update

```sh
omarchy plugin update studio.bulkhead.scrypted
```

Upgrading from an earlier `guydada.scrypted` install? Remove it first with `omarchy plugin remove guydada.scrypted`, then install under `studio.bulkhead.scrypted`. Your settings and saved sign-in are kept.

Omarchy shows the incoming changes and asks before applying them.

## Remove

1. Open **Settings → Server connection** and click **Sign out**. This closes open PiP windows, deletes the saved password from your keyring, and clears cached stream data.
2. Remove the plugin:

   ```sh
   omarchy plugin remove studio.bulkhead.scrypted
   ```

If you removed the plugin without signing out, close any remaining PiP windows, clear the `omarchy-scrypted` keyring entry, and delete the runtime cache:

```sh
secret-tool clear service omarchy-scrypted
[ -n "${XDG_RUNTIME_DIR:-}" ] && rm -rf "$XDG_RUNTIME_DIR/omarchy-scrypted"
rm -rf "${XDG_STATE_HOME:-$HOME/.local/state}/omarchy-scrypted"
```

Your server URLs and display preferences stay in `~/.config/omarchy/scrypted.json`. To delete them as well:

```sh
rm ~/.config/omarchy/scrypted.json
```

Snapshots you saved in `~/Pictures/Scrypted` are never deleted.

## Hotkeys and IPC

Bind any camera to a Hyprland shortcut using `omarchy-shell`:

```sh
omarchy-shell studio.bulkhead.scrypted toggle
omarchy-shell studio.bulkhead.scrypted pip "Front Door"
omarchy-shell studio.bulkhead.scrypted toggleMute "Front Door"
omarchy-shell studio.bulkhead.scrypted closeAllPips
```

## Using cameras in Omarchy Home

Scrypted works on its own. With both plugins at version 0.2.0 or later, choose **Scrypted** in [Omarchy Home](https://github.com/Bulkhead-Studio/omarchy-home) settings. Its **Cameras** tab mirrors the visible grid, including pin order, thumbnails and PiP status. Hide or pin cameras and set the thumbnail interval here in Scrypted. Turning refresh **Off** still allows one image when you open the tab or refresh manually.

Home uses the local `studio.bulkhead.scrypted.cameras` IPC target. The `inventory` method returns version 1 of the visible camera list. The `refresh` method accepts `open`, `refresh`, `thumbnails` or `playback` for a single update. The `openPip` method takes the exact ID of a visible, online camera and leaves an existing window open. The shortcut commands above still accept camera names.

## How streaming works

- **In the tray panel:** Uses Scrypted's `@scrypted/snapshot` plugin over HTTPS (`:10443`) into RAM tmpfs (`$XDG_RUNTIME_DIR/omarchy-scrypted`), refreshing only while the camera grid, focus view or Home’s Cameras tab is open.
- **On LAN:** Floating `mpv` PiP windows connect directly to each camera's `@scrypted/prebuffer-mixin` RTSP rebroadcast URL with `?prebuffer=0` (real-time live edge, zero server-side transcoding) and reconnect automatically on stream drops.
- **Remote / Tailscale fallback:** If you configure an optional fallback URL and direct LAN RTSP ports are unreachable, panel thumbnails keep working over `:10443` and PiP automatically falls back to a localhost-only snapshot stream bridge.

See [design decisions](DECISIONS.md) and [security](SECURITY.md).

## License

Omarchy Scrypted is released under the [MIT license](LICENSE). Not affiliated with Scrypted.
