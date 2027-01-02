// One Scrypted session per shell, shared by all its bar widgets.
import QtQuick
import Quickshell.Io
import qs.Commons

QtObject {
  id: root
  property int openPanels: 0
  readonly property string scryptedHelper: decodeURIComponent(Qt.resolvedUrl("../scrypted.py").toString().replace(/^file:\/\//, ""))
  readonly property string pipHelper: decodeURIComponent(Qt.resolvedUrl("../pip.py").toString().replace(/^file:\/\//, ""))

  property ScryptedState ctrl: ScryptedState {
    id: scrypted
    onScryptedRequest: function(job) {
      var args = ["timeout", "-k", "1", "20", "python3", "-B", root.scryptedHelper, job.action]
      if (job.args && job.args.length) args = args.concat(job.args)
      scryptedProc.payload = job.stdin ? JSON.stringify(job.stdin) : ""
      scryptedProc.stdinEnabled = scryptedProc.payload !== ""
      scryptedProc.command = args
      scryptedProc.running = true
    }
    onSnapshotRequest: function(job) {
      var idArg = (job.ids || []).join(",")
      var wArg = String(job.width || 640)
      snapshotProc.command = ["timeout", "-k", "1", "18", "python3", "-B", root.scryptedHelper, "snapshots", idArg, wArg]
      snapshotProc.running = true
    }
    onPipRequest: function(job) {
      var args = ["timeout", "-k", "1", "15", "python3", "-B", root.pipHelper, job.action]
      if (job.args && job.args.length) args = args.concat(job.args)
      pipProc.command = args
      pipProc.running = true
    }
    onNoticeKeyChanged: {
      if (noticeKey !== "") noticeClearTimer.restart()
    }
  }

  property Process _scryptedProc: Process {
    id: scryptedProc
    property string payload: ""
    stdout: StdioCollector { id: scryptedOut }
    onStarted: {
      if (stdinEnabled) {
        write(payload)
        payload = ""
        stdinEnabled = false
      }
    }
    onExited: {
      payload = ""
      stdinEnabled = false
      var data
      try { data = JSON.parse(scryptedOut.text) }
      catch (err) { data = { status: "error" } }
      scrypted.finishScrypted(data)
    }
  }

  property Process _snapshotProc: Process {
    id: snapshotProc
    stdout: StdioCollector { id: snapshotOut }
    onExited: {
      var data
      try { data = JSON.parse(snapshotOut.text) }
      catch (err) { data = { status: "error" } }
      scrypted.finishSnapshots(data)
    }
  }

  property Process _pipProc: Process {
    id: pipProc
    stdout: StdioCollector { id: pipOut }
    onExited: {
      var data
      try { data = JSON.parse(pipOut.text) }
      catch (err) { data = { status: "error" } }
      scrypted.finishPip(data, command.includes("--quick"))
    }
  }

  // Count eight idle seconds from the last PiP job. A quick PID check
  // must not take the slot of a viewer's detailed playback refresh.
  property Timer pipWatchTimer: Timer {
    interval: 8000
    repeat: true
    running: scrypted.activePipCount > 0 && !scrypted.pipBusy
    onTriggered: scrypted.refreshPips(root.openPanels === 0)
  }

  property Timer noticeClear: Timer {
    id: noticeClearTimer
    interval: 3500
    repeat: false
    onTriggered: scrypted.noticeKey = ""
  }

  Component.onCompleted: scrypted.loadStatus()

  // Public, versioned IPC. Reading the inventory never starts a job.
  property ShellIpc cameras: ShellIpc {
    target: "studio.bulkhead.scrypted.cameras"
    function inventory(): string { return JSON.stringify(scrypted.cameraFeed()) }
    function refresh(request: string): void { scrypted.refreshFeed(request) }
    function openPip(id: string): bool { return scrypted.openVisiblePip(id) }
  }
}
