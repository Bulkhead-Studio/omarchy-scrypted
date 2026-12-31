# Omarchy Scrypted

Start with [README](README.md) and [decisions](DECISIONS.md). The bar panel lives in [BarWidget.qml](qml/BarWidget.qml), shared service in [Service.qml](qml/Service.qml), state in [ScryptedState.qml](qml/ScryptedState.qml), Scrypted API + snapshots in [scrypted.py](scrypted.py), and multi-window mpv PiP in [pip.py](pip.py).

```sh
scripts/check-invariants.py --self-test
QT_QPA_PLATFORM=offscreen /usr/lib/qt6/bin/qmltestrunner -input tests
omarchy plugin validate .
python3 -B scrypted.py status
python3 -B pip.py status
```

- Follow BPINP (Best Part Is No Part) — keep changes clean and minimal, and research SOTA / existing solutions outside the repo before reinventing the wheel.
- Keep camera polling strictly gated on an open panel. Never write passwords or RTSP URLs to config files, stdout, or process argv.
- Git: work directly on `main` with linear commits (no feature branches, worktrees, or PRs); run `scripts/check-invariants.py` before pushing.
