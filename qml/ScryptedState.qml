// State machine for Scrypted discovery, snapshot refreshes, and mpv PiP windows.
// Isolated from Process/BarWidget so Qt Quick Test can drive every state transition.
import QtQuick
import "Model.js" as Model

QtObject {
  id: state

  property bool initialized: false
  property bool configured: false
  property bool hasPassword: false
  property bool mpvAvailable: true
  property bool secretToolAvailable: true
  property bool busy: false
  property bool snapshotBusy: false
  property bool pipBusy: false

  property string statusCode: "ok"
  property string route: ""
  property string noticeKey: ""

  // Server & user preferences (mirrors ~/.config/omarchy/scrypted.json; never holds password).
  property string primaryUrl: ""
  property string fallbackUrl: ""
  property string username: ""
  property bool allowSelfSigned: false
  property int refreshSeconds: 3
  property var hiddenCameras: []
  property var pinnedCameras: []
  property string pipSize: "medium"
  property string pipCorner: "bottom-right"
  property bool openWithAudio: false

  property var rawCameras: []
  property var pips: []
  property int snapshotEpoch: 0
  property int inventoryRevision: 0

  readonly property var allCameras: Model.orderCameras(rawCameras, hiddenCameras, pinnedCameras)
  readonly property var visibleCameras: allCameras.filter(cam => !cam.hidden)
  // Changes only when visible cameras are added, removed, or reordered so grid
  // delegates survive periodic snapshot and discovery refreshes without flashing.
  property var visibleCameraIds: []
  readonly property int hiddenCount: allCameras.length - visibleCameras.length

  function _syncVisibleCameraIds() {
    const next = visibleCameras.map(function(c) { return c.id })
    if (next.length === visibleCameraIds.length) {
      let same = true
      for (let i = 0; i < next.length; i++) {
        if (next[i] !== visibleCameraIds[i]) { same = false; break }
      }
      if (same) return
    }
    visibleCameraIds = next
  }

  onVisibleCamerasChanged: _syncVisibleCameraIds()
  Component.onCompleted: _syncVisibleCameraIds()
  readonly property int onlineCount: {
    var n = 0
    for (var i = 0; i < visibleCameras.length; i++) {
      if (visibleCameras[i].online) n++
    }
    return n
  }
  readonly property int activePipCount: pips ? pips.length : 0

  property var _pendingAction: null
  property var _pipQueue: []

  signal connectionReset()
  signal scryptedRequest(var job)
  signal snapshotRequest(var job)
  signal pipRequest(var job)

  function pipFor(cameraId) {
    return Model.findPip(pips, cameraId)
  }

  function hasPip(cameraId) {
    return pipFor(cameraId) !== null
  }

  function matchCamera(query) {
    return Model.matchCamera(visibleCameras, query) || Model.matchCamera(allCameras, query)
  }

  // IPC v1 projects only display data. Thumbnail files stay in our private
  // runtime directory. Consumers get the camera id and revision, never a URL.
  function cameraFeed() {
    var list = configured ? visibleCameras.slice(0, 64) : []
    return {
      version: 1, initialized: initialized, configured: configured,
      busy: busy, error: statusCode !== "ok" && statusCode !== "unconfigured",
      allHidden: configured && !list.length && hiddenCount > 0,
      refreshSeconds: refreshSeconds, revision: inventoryRevision,
      cameras: list.map(cam => {
        var pip = pipFor(cam.id)
        return {
          id: cam.id, name: cam.name, room: cam.room, online: cam.online, pinned: cam.pinned,
          resolution: cam.resolution, snapshotTs: cam.online && cam.snapshotPath ? cam.snapshotTs : 0,
          playback: !pip ? "" : pip.paused ? "paused" : pip.muted ? "muted" : "playing"
        }
      })
    }
  }

  // Each request is one-shot. A viewer disappearing can never leave a
  // background subscription behind or overwrite an in-flight settings edit.
  function refreshFeed(request) {
    if (request === "open" || request === "refresh") {
      if (!busy) {
        if (configured) discover(request === "open" ? 60 : 0)
        else { loadStatus(); return }
      }
      if (!pipBusy) refreshPips(false)
    } else if (request === "thumbnails" && configured && !busy) {
      requestSnapshots([], 384)
    } else if (request === "playback" && activePipCount && !pipBusy) {
      refreshPips(false)
    }
  }

  function openVisiblePip(id) {
    if (!configured || !visibleCameras.some(c => c.id === id && c.online)) return false
    if (hasPip(id)) return true
    if (_pipQueue.length >= 8) return false
    openPip(id)
    return true
  }

  function applyConfig(cfg) {
    if (!cfg || typeof cfg !== "object") return
    if (cfg.primaryUrl !== undefined) primaryUrl = String(cfg.primaryUrl || "")
    if (cfg.fallbackUrl !== undefined) fallbackUrl = String(cfg.fallbackUrl || "")
    if (cfg.username !== undefined) username = String(cfg.username || "")
    if (cfg.allowSelfSigned !== undefined) allowSelfSigned = !!cfg.allowSelfSigned
    if (cfg.refreshSeconds !== undefined) refreshSeconds = Number(cfg.refreshSeconds)
    if (Array.isArray(cfg.hiddenCameras)) hiddenCameras = cfg.hiddenCameras.slice()
    if (Array.isArray(cfg.pinnedCameras)) pinnedCameras = cfg.pinnedCameras.slice()
    if (cfg.pipSize !== undefined) pipSize = String(cfg.pipSize || "medium")
    if (cfg.pipCorner !== undefined) pipCorner = String(cfg.pipCorner || "bottom-right")
    if (cfg.openWithAudio !== undefined) openWithAudio = !!cfg.openWithAudio
  }

  function _enqueueScrypted(job) {
    if (busy) {
      if (_pendingAction && _pendingAction.action === "signout" && job.action !== "signout") {
        return
      }
      _pendingAction = job
      return
    }
    busy = true
    scryptedRequest(job)
  }

  function _enqueuePip(job) {
    if (pipBusy) {
      if (_pipQueue.length < 8) _pipQueue = _pipQueue.concat([job])
      return
    }
    pipBusy = true
    pipRequest(job)
  }

  function loadStatus() {
    _enqueueScrypted({ action: "status" })
    refreshPips()
  }

  function discover(maxAgeSeconds) {
    if (!configured) return
    statusCode = "ok"
    var age = Number(maxAgeSeconds || 0)
    var args = age > 0 ? ["--max-age", String(Math.floor(age))] : []
    _enqueueScrypted({ action: "discover", args: args })
  }

  function configure(form) {
    statusCode = "ok"
    _enqueueScrypted({ action: "configure", stdin: form })
  }

  function signOut() {
    statusCode = "ok"
    _enqueueScrypted({ action: "signout" })
    closeAllPips()
  }

  function savePreferences(patch, shouldReflow) {
    applyConfig(patch)
    _enqueueScrypted({
      action: "preferences",
      stdin: {
        refreshSeconds: refreshSeconds,
        hiddenCameras: hiddenCameras,
        pinnedCameras: pinnedCameras,
        pipSize: pipSize,
        pipCorner: pipCorner,
        openWithAudio: openWithAudio,
        allowSelfSigned: allowSelfSigned
      }
    })
    if (shouldReflow && activePipCount > 0) reflowPips()
  }

  function toggleHidden(cameraId) {
    savePreferences({ hiddenCameras: Model.toggleInList(hiddenCameras, cameraId) }, false)
  }

  function togglePinned(cameraId) {
    savePreferences({ pinnedCameras: Model.toggleInList(pinnedCameras, cameraId) }, false)
  }

  function requestSnapshots(cameraIds, width) {
    if (!configured || snapshotBusy) return
    var ids = cameraIds && cameraIds.length ? cameraIds : visibleCameras.filter(function(c) { return c.online }).map(function(c) { return c.id })
    if (!ids.length) return
    snapshotBusy = true
    snapshotRequest({ action: "snapshots", ids: ids, width: width || 640 })
  }

  function saveSnapshot(cameraId) {
    if (!configured || !cameraId) return
    _enqueueScrypted({ action: "save-snapshot", args: [String(cameraId)] })
  }

  function refreshPips(quick) {
    _enqueuePip({ action: "status", args: quick ? ["--quick"] : [] })
  }

  function openPip(cameraId) {
    if (!cameraId) return
    statusCode = "ok"
    _enqueuePip({ action: "open", args: [String(cameraId)] })
  }

  function togglePip(cameraId) {
    if (!cameraId) return
    statusCode = "ok"
    _enqueuePip({ action: "toggle", args: [String(cameraId)] })
  }

  function closePip(cameraId) {
    if (!cameraId) return
    _enqueuePip({ action: "close", args: [String(cameraId)] })
  }

  function closeAllPips() {
    _enqueuePip({ action: "close-all" })
  }

  function toggleMute(cameraId) {
    if (!cameraId) return
    _enqueuePip({ action: "mute", args: [String(cameraId), "toggle"] })
  }

  function toggleFullscreen(cameraId) {
    if (!cameraId) return
    _enqueuePip({ action: "fullscreen", args: [String(cameraId)] })
  }

  function reflowPips() {
    _enqueuePip({ action: "reflow" })
  }

  function finishScrypted(data) {
    busy = false
    if (!data || typeof data !== "object") {
      statusCode = "error"
    } else if (data.status === "ok") {
      initialized = true
      statusCode = "ok"
      if (data.config) applyConfig(data.config)
      if (data.configured !== undefined) {
        configured = !!data.configured
        connectionReset()
      }
      if (data.hasPassword !== undefined) hasPassword = !!data.hasPassword
      if (data.mpvAvailable !== undefined) mpvAvailable = !!data.mpvAvailable
      if (data.secretToolAvailable !== undefined) secretToolAvailable = !!data.secretToolAvailable
      if (data.route !== undefined) route = String(data.route || "")
      if (Array.isArray(data.cameras)) {
        rawCameras = data.cameras.slice()
        inventoryRevision++
      }
    } else if (data.status === "saved") {
      statusCode = "ok"
      noticeKey = data.copied ? "snapshotSavedCopied" : "snapshotSaved"
    } else {
      initialized = true
      statusCode = String(data.status || "error")
      if (statusCode === "authRequired") {
        configured = false
        hasPassword = false
        connectionReset()
      }
    }

    if (_pendingAction) {
      var next = _pendingAction
      _pendingAction = null
      _enqueueScrypted(next)
    }
  }

  function finishSnapshots(data) {
    snapshotBusy = false
    if (!data || typeof data !== "object" || data.status !== "ok") return
    if (data.route) route = String(data.route)
    var updated = data.updated
    if (!updated || typeof updated !== "object") return
    var nextCameras = []
    var changed = false
    for (var i = 0; i < rawCameras.length; i++) {
      var cam = rawCameras[i]
      var copy = Object.assign({}, cam)
      var entry = updated[String(cam.id)]
      if (entry) {
        copy.snapshotPath = entry.ok && entry.path ? String(entry.path) : ""
        copy.snapshotTs = copy.snapshotPath ? Number(entry.ts || Date.now()) : 0
        changed = true
      }
      nextCameras.push(copy)
    }
    if (changed) {
      snapshotEpoch += 1
      rawCameras = nextCameras
    }
  }

  function finishPip(data, quick) {
    pipBusy = false
    if (data && typeof data === "object") {
      // A quick PID check cannot tell whether the player is paused or muted.
      if (Array.isArray(data.pips)) pips = data.pips.map(pip => {
        var previous = quick && pipFor(pip.id)
        return previous && previous.pid === pip.pid ? previous : pip
      })
      if (data.status && data.status !== "ok") {
        statusCode = String(data.status)
      }
    }
    if (_pipQueue.length > 0) {
      var next = _pipQueue[0]
      _pipQueue = _pipQueue.slice(1)
      _enqueuePip(next)
    }
  }

  function loadPreviewMock() {
    initialized = true
    configured = true
    hasPassword = true
    mpvAvailable = true
    secretToolAvailable = true
    statusCode = "ok"
    route = "primary"
    primaryUrl = "https://192.0.2.10:10443"
    fallbackUrl = "https://scrypted.example:10443"
    username = "demo"
    allowSelfSigned = true
    // Synthetic scenes drawn for this mock; no real camera, address, or stream is involved.
    pinnedCameras = ["10", "11"]
    rawCameras = [
      { id: "10", name: "Front Door", type: "Doorbell", online: true, hasSnapshot: true, hasRtsp: true, rtspReachable: true, hasMotion: true, motionDetected: true, resolution: "1920x1080", codec: "h264/aac", snapshotPath: previewScene("front-door"), snapshotTs: 0 },
      { id: "11", name: "Driveway", type: "Camera", online: true, hasSnapshot: true, hasRtsp: true, rtspReachable: true, hasMotion: true, motionDetected: false, resolution: "2560x1440", codec: "h264/aac", snapshotPath: previewScene("driveway"), snapshotTs: 0 },
      { id: "12", name: "Backyard", type: "Camera", online: true, hasSnapshot: true, hasRtsp: true, rtspReachable: true, hasMotion: true, motionDetected: false, resolution: "2560x1440", codec: "h264/aac", snapshotPath: previewScene("backyard"), snapshotTs: 0 },
      { id: "13", name: "Garage", type: "Camera", online: true, hasSnapshot: true, hasRtsp: true, rtspReachable: true, hasMotion: false, motionDetected: false, resolution: "1920x1080", codec: "h264", snapshotPath: previewScene("garage"), snapshotTs: 0 }
    ]
    pips = [
      { id: "10", name: "Front Door", pid: 1, mode: "rtsp", muted: true, paused: false }
    ]
  }

  function previewScene(name) {
    return decodeURIComponent(Qt.resolvedUrl("../assets/preview/" + name + ".svg").toString().replace(/^file:\/\//, ""))
  }
}
