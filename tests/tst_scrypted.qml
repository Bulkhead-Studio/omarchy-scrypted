// Qt Quick Test for Model.js and ScryptedState.qml (runs headless without Scrypted or mpv).
import QtQuick
import QtTest
import "../qml"
import "../qml/Model.js" as Model

TestCase {
  name: "Scrypted"

  Component { id: stateComp; ScryptedState {} }
  Component { id: panelComp; PanelState {} }
  property var panel
  property var st
  property var scryptedJobs
  property var snapshotJobs
  property var pipJobs

  function init() {
    scryptedJobs = []
    snapshotJobs = []
    pipJobs = []
    st = createTemporaryObject(stateComp, this)
    panel = createTemporaryObject(panelComp, this, {ctrl:st})
    st.scryptedRequest.connect(function(job) { scryptedJobs = scryptedJobs.concat([job]) })
    st.snapshotRequest.connect(function(job) { snapshotJobs = snapshotJobs.concat([job]) })
    st.pipRequest.connect(function(job) { pipJobs = pipJobs.concat([job]) })
  }

  function test_sanitize_neutralizes_markup_and_tracker_tags() {
    var payload = 'Porch <img src="https://example.invalid/tracker"> <b>Cam</b>\n\x07'
    var clean = Model.sanitizePlainText(payload, 80)
    compare(clean.indexOf("<"), -1)
    compare(clean.indexOf(">"), -1)
    compare(clean.indexOf("img"), -1)
    compare(clean, "Porch Cam")

    var tip = Model.sanitizeTooltip("Front Door & <script>alert(1)</script> Yard")
    compare(tip.indexOf("<"), -1)
    compare(tip.indexOf("&"), -1)
    verify(tip.indexOf("Front Door") >= 0)
  }

  function test_url_draft_validation() {
    verify(Model.isValidUrlDraft("https://192.0.2.10:10443"))
    verify(Model.isValidUrlDraft("HTTPS://192.0.2.10:10443"))
    verify(Model.isValidUrlDraft("192.0.2.10:10443"))
    verify(Model.isValidUrlDraft("https://scrypted.example:10443"))
    verify(Model.isValidUrlDraft("https://[2001:db8::1]:10443"))
    verify(!Model.isValidUrlDraft("http://192.0.2.10:10443"))
    verify(!Model.isValidUrlDraft("HTTP://192.0.2.10:10443"))
    verify(!Model.isValidUrlDraft("http://scrypted.example:10443"))
    verify(!Model.isValidUrlDraft("http:192.0.2.10"))
    verify(!Model.isValidUrlDraft("ftp://192.0.2.10"))
    verify(!Model.isValidUrlDraft(""))
    verify(!Model.isValidUrlDraft("https://user:pass@192.0.2.10:10443"))
    verify(!Model.isValidUrlDraft("https://192.0.2.10:10443?token=abc"))
    verify(!Model.isValidUrlDraft("javascript:alert(1)"))
    compare(Model.fileUrlWithVersion("https://example.invalid/a.jpg", 1), "")
    compare(Model.fileUrlWithVersion("relative/a.jpg", 1), "")
    compare(Model.fileUrlWithVersion("/run/user/1000/omarchy-scrypted/snap-1.jpg", 42), "file:///run/user/1000/omarchy-scrypted/snap-1.jpg?v=42")
  }

  function test_camera_ordering_pinning_hiding_and_matching() {
    var raw = [
      { id: "1", name: "Offline Cam", online: false, resolution: "" },
      { id: "2", name: "Legacy <img src=x> Cam", online: true, resolution: "" },
      { id: "3", name: "Backyard", online: true, resolution: "2560x1440 @ 1500 Kb/s" },
      { id: "4", name: "Front Door", online: true, resolution: "2304x1296 @ 600 Kb/s" }
    ]
    st.applyConfig({ hiddenCameras: ["2"], pinnedCameras: ["4"] })
    st.rawCameras = raw
    var visible = st.visibleCameras
    compare(visible.length, 3)
    compare(visible[0].id, "4")
    compare(visible[0].resolution, "2304\u00d71296")
    compare(visible[1].id, "3")
    compare(visible[2].id, "1")

    var all = st.allCameras
    compare(all.length, 4)
    compare(all[2].name.indexOf("<"), -1)

    compare(Model.matchCamera(all, "front door").id, "4")
    compare(Model.matchCamera(all, "3").id, "3")
    compare(Model.matchCamera(all, "yard").id, "3")
    compare(Model.matchCamera(all, "missing"), null)
  }

  function test_hidden_cameras_expand_restore_and_collapse() {
    st.loadPreviewMock()
    st.applyConfig({ hiddenCameras: ["11", "12", "unknown"] })
    compare(st.hiddenCount, 2)
    compare(panel.hiddenCameraRows.length, 0)
    compare(st.visibleCameras.map(cam => cam.id), ["10", "13"])
    panel.hiddenExpanded = true
    compare(panel.hiddenCameraRows.map(cam => cam.id), ["11", "12"])
    st.toggleHidden("11")
    compare(st.visibleCameras.map(cam => cam.id), ["10", "11", "13"])
    compare(panel.hiddenCameraRows.map(cam => cam.id), ["12"])
    st.toggleHidden("12")
    compare(st.hiddenCount, 0)
    verify(!panel.hiddenExpanded)
    st.applyConfig({ hiddenCameras: ["10", "11", "12", "13"] })
    compare(st.visibleCameras.length, 0)
    panel.hiddenExpanded = true
    compare(panel.hiddenCameraRows.length, 4)
    panel.resetSettingsView()
    compare(panel.hiddenCameraRows.length, 0)
    compare(st.hiddenCount, 4)
  }

  function test_connection_form_setup_edit_and_signout() {
    st.finishScrypted({ status: "ok", configured: false, hasPassword: false })
    verify(panel.showConnectionForm)
    var connected = { status: "ok", configured: true, hasPassword: true }
    st.finishScrypted(connected)
    verify(!panel.showConnectionForm)
    panel.editingConnection = true
    verify(panel.showConnectionForm)
    const second = createTemporaryObject(panelComp, this, {ctrl:st})
    verify(!second.showConnectionForm)
    st.finishScrypted({ status: "authFailed" })
    verify(panel.showConnectionForm)
    st.finishScrypted(connected)
    verify(!panel.showConnectionForm)
    panel.editingConnection = true
    panel.resetSettingsView()
    verify(!panel.showConnectionForm)
    panel.editingConnection = true
    st.finishScrypted({ status: "ok", configured: false, hasPassword: false })
    verify(panel.showConnectionForm)
    verify(!panel.editingConnection)
    st.finishScrypted(connected)
    st.finishScrypted({ status: "authRequired" })
    verify(panel.showConnectionForm)
    verify(!st.hasPassword)
  }

  function test_state_multi_pip_muted_by_default_and_serialization() {
    st.loadStatus()
    compare(scryptedJobs.length, 1)
    compare(scryptedJobs[0].action, "status")
    compare(pipJobs.length, 1)
    compare(pipJobs[0].action, "status")

    st.finishScrypted({
      status: "ok",
      configured: true,
      hasPassword: true,
      route: "primary",
      config: { primaryUrl: "https://192.0.2.10:10443", username: "demo", pipSize: "medium", pipCorner: "bottom-right", openWithAudio: false },
      cameras: [
        { id: "101", name: "Front Door", online: true, hasSnapshot: true, rtspReachable: true, resolution: "1920x1080 @ 1200 Kb/s" },
        { id: "102", name: "Backyard", online: true, hasSnapshot: true, rtspReachable: true, resolution: "2560x1440 @ 1500 Kb/s" }
      ]
    })
    st.finishPip({ status: "ok", pips: [] })
    compare(st.onlineCount, 2)
    compare(st.activePipCount, 0)

    // Open three PiP actions rapidly (all preserved in FIFO _pipQueue).
    st.togglePip("101")
    st.togglePip("102")
    st.toggleMute("101")
    compare(pipJobs.length, 2)
    compare(pipJobs[1].action, "toggle")
    compare(pipJobs[1].args[0], "101")

    st.finishPip({
      status: "ok",
      pips: [{ id: "101", name: "Front Door", pid: 1001, mode: "rtsp", muted: true, paused: false }]
    })
    compare(pipJobs.length, 3)
    compare(pipJobs[2].args[0], "102")

    st.finishPip({
      status: "ok",
      pips: [
        { id: "101", name: "Front Door", pid: 1001, mode: "rtsp", muted: true, paused: false },
        { id: "102", name: "Backyard", pid: 1002, mode: "rtsp", muted: true, paused: false }
      ]
    })
    compare(pipJobs.length, 4)
    compare(pipJobs[3].action, "mute")
    compare(pipJobs[3].args[0], "101")
    st.finishPip({
      status: "ok",
      pips: [
        { id: "101", name: "Front Door", pid: 1001, mode: "rtsp", muted: false, paused: false },
        { id: "102", name: "Backyard", pid: 1002, mode: "rtsp", muted: true, paused: false }
      ]
    })
    compare(st.activePipCount, 2)
    verify(st.hasPip("101"))
    verify(st.hasPip("102"))
    compare(st.pipFor("101").muted, false)
    compare(st.pipFor("102").muted, true)

    // Changing PiP corner triggers reflow while PiPs are open.
    st.savePreferences({ pipCorner: "top-right" }, true)
    compare(pipJobs.length, 5)
    compare(pipJobs[4].action, "reflow")
    st.finishScrypted({ status: "ok" })
    st.finishPip({ status: "ok", pips: st.pips })

    // Snapshot update bumps snapshotEpoch and updates camera path/ts.
    st.requestSnapshots(["101"], 640)
    compare(snapshotJobs.length, 1)
    st.finishSnapshots({
      status: "ok",
      route: "primary",
      updated: { "101": { ok: true, path: "/run/user/1000/omarchy-scrypted/snap-101.jpg", ts: 123456 } }
    })
    compare(st.snapshotEpoch, 1)
    compare(st.visibleCameras[0].id, "102")
    compare(st.visibleCameras[1].id, "101")
    compare(st.visibleCameras[1].snapshotTs, 123456)
  }

  function test_camera_feed_only_visible_display_fields_and_exact_ids() {
    st.finishScrypted({status:"ok", configured:true,
      config:{username:"private-user", hiddenCameras:["2"], pinnedCameras:["3"]},
      cameras:[
        {id:"1", name:"Door", online:true, snapshotPath:"/private", snapshotTs:5},
        {id:"2", name:"Private", online:true},
        {id:"3", name:"Door", room:"Hall", online:true},
        {id:"4", name:"Yard", online:false, snapshotPath:"/private", snapshotTs:9}
      ]})
    const feed = st.cameraFeed()
    compare(feed.version, 1)
    compare(feed.cameras.map(c => c.id), ["3","1","4"])
    compare(feed.cameras[0].room, "Hall")
    verify(feed.cameras[0].pinned)
    compare(feed.cameras[1].snapshotTs, 5)
    compare(feed.cameras[2].snapshotTs, 0)
    verify(!JSON.stringify(feed).toLowerCase().includes("private"))
    compare(scryptedJobs.length + snapshotJobs.length + pipJobs.length, 0)
    verify(!st.openVisiblePip("Door"))
    verify(!st.openVisiblePip("2"))
    verify(!st.openVisiblePip("4"))
    verify(st.openVisiblePip("1"))
    compare(pipJobs[0], {action:"open", args:["1"]})
    st.finishPip({status:"ok", pips:[{id:"1", pid:321, muted:true}]})
    verify(st.openVisiblePip("1"))
    compare(pipJobs.length, 1)
    compare(st.cameraFeed().cameras[1].playback, "muted")
    st.finishPip({status:"ok", pips:[{id:"1", pid:321, paused:true}]})
    st.finishPip({status:"ok", pips:[{id:"1", pid:321, paused:false}]}, true)
    compare(st.cameraFeed().cameras[1].playback, "paused")
    st.finishPip({status:"ok", pips:[{id:"1", pid:321, muted:false}]})
    compare(st.cameraFeed().cameras[1].playback, "playing")
    st.finishPip({status:"ok", pips:[]}, true)
    compare(st.cameraFeed().cameras[1].playback, "")
    st.hiddenCameras = ["1","2","3","4"]
    verify(st.cameraFeed().allHidden)
    compare(st.cameraFeed().cameras.length, 0)
    st.hiddenCameras = []
    st.finishScrypted({status:"authRequired"})
    compare(st.cameraFeed().cameras.length, 0)
    verify(!st.openVisiblePip("1"))
  }

  function test_feed_refreshes_once_and_never_supersedes_edits() {
    st.loadPreviewMock()
    st.hiddenCameras = ["11"]
    st.refreshFeed("open")
    compare(scryptedJobs[0], {action:"discover", args:["--max-age","60"]})
    st.savePreferences({refreshSeconds:0},false)
    st.refreshFeed("refresh")
    st.finishScrypted({status:"ok", cameras:st.rawCameras})
    compare(scryptedJobs[1].action, "preferences")
    st.finishScrypted({status:"ok"})
    compare(st.cameraFeed().refreshSeconds, 0)
    st.refreshFeed("thumbnails")
    st.refreshFeed("thumbnails")
    compare(snapshotJobs.length, 1)
    compare(snapshotJobs[0].ids, ["10", "12", "13"])
    st.finishSnapshots({status:"ok", updated:{"10":{ok:true, path:"/private", ts:900}}})
    compare(st.cameraFeed().cameras[0].snapshotTs, 900)
    st.finishSnapshots({status:"ok", updated:{"10":{ok:false}}})
    compare(st.cameraFeed().cameras[0].snapshotTs, 0)
    compare(st.cameraFeed().revision, 1)
    st.refreshFeed("refresh")
    compare(scryptedJobs[2], {action:"discover", args:[]})
  }

  function test_signout_not_dropped_by_refresh() {
    st.loadStatus()
    compare(st.busy, true)
    st.signOut()
    st.discover(0)
    st.finishScrypted({ status: "ok", configured: true, cameras: [] })
    compare(scryptedJobs[scryptedJobs.length - 1].action, "signout")
  }

  function test_error_status_surfaces_cleanly() {
    st.configure({ primaryUrl: "https://192.0.2.10:10443", username: "demo", password: "bad", allowSelfSigned: false })
    st.finishScrypted({ status: "tlsError" })
    compare(st.statusCode, "tlsError")
    compare(st.busy, false)
  }

  Component { id: imageComp; Image { sourceSize.width: 256; sourceSize.height: 144 } }
  Component { id: stillComp; StillImage { width: 256; height: 144; targetWidth: 256; targetHeight: 144 } }

  function test_visible_camera_ids_stay_stable_across_discovery_and_snapshots() {
    var idChanges = 0
    st.visibleCameraIdsChanged.connect(function() { idChanges += 1 })
    st.finishScrypted({
      status: "ok",
      configured: true,
      cameras: [
        { id: "10", name: "Front Door", online: true, resolution: "1920x1080", snapshotPath: "/run/snap-10.jpg", snapshotTs: 100 },
        { id: "11", name: "Driveway", online: true, resolution: "1920x1080", snapshotPath: "/run/snap-11.jpg", snapshotTs: 100 }
      ]
    })
    compare(st.visibleCameraIds, ["11", "10"])
    compare(idChanges, 1)
    compare(Model.findCamera(st.visibleCameras, "10").name, "Front Door")
    compare(Model.findCamera(st.visibleCameras, "99"), null)

    // Repeat discovery with identical order must not churn visibleCameraIds.
    st.finishScrypted({
      status: "ok",
      configured: true,
      cameras: [
        { id: "10", name: "Front Door", online: true, resolution: "1920x1080", snapshotPath: "/run/snap-10.jpg", snapshotTs: 150 },
        { id: "11", name: "Driveway", online: true, resolution: "1920x1080", snapshotPath: "/run/snap-11.jpg", snapshotTs: 150 }
      ]
    })
    compare(idChanges, 1)

    // Snapshot refreshes must update timestamps without rebuilding tiles.
    st.finishSnapshots({
      status: "ok",
      updated: {
        "10": { ok: true, path: "/run/snap-10.jpg", ts: 200 },
        "11": { ok: true, path: "/run/snap-11.jpg", ts: 200 }
      }
    })
    compare(idChanges, 1)
    compare(Model.findCamera(st.visibleCameras, "10").snapshotTs, 200)

    // Pinning or hiding changes visible order and does emit visibleCameraIdsChanged.
    st.togglePinned("10")
    compare(st.visibleCameraIds, ["10", "11"])
    compare(idChanges, 2)
    st.toggleHidden("11")
    compare(st.visibleCameraIds, ["10"])
    compare(idChanges, 3)
  }

  function test_still_image_double_buffers_without_dropping_ready_state() {
    var pathA = st.previewScene("front-door")
    var pathB = st.previewScene("driveway")
    var still = createTemporaryObject(stillComp, this, {
      sourceUrl: Model.fileUrlWithVersion(pathA, 1)
    })
    verify(still.ready)

    var droppedReady = false
    still.readyChanged.connect(function() { if (!still.ready) droppedReady = true })

    // Updating version on the same camera must never flash back to not-ready.
    still.sourceUrl = Model.fileUrlWithVersion(pathA, 2)
    tryCompare(still, "_frontIsA", true, 1000)
    verify(still.ready)
    verify(!droppedReady)

    // Switching to another camera image also swaps cleanly without dropping ready.
    still.sourceUrl = Model.fileUrlWithVersion(pathB, 3)
    tryCompare(still, "_frontIsA", false, 1000)
    verify(still.ready)
    verify(!droppedReady)

    // Clearing sourceUrl releases both textures (zero idle VRAM).
    still.sourceUrl = ""
    verify(!still.ready)
  }

  function test_preview_mock_is_synthetic_and_every_scene_renders() {
    st.loadPreviewMock()
    compare(st.visibleCameras.map(function(c) { return c.name }), ["Front Door", "Driveway", "Backyard", "Garage"])
    compare(st.onlineCount, 4)
    compare(st.activePipCount, 1)
    compare(st.primaryUrl, "https://192.0.2.10:10443")
    compare(st.username, "demo")
    // The mock is state only: it must never ask for a helper process.
    compare(scryptedJobs.length + snapshotJobs.length + pipJobs.length, 0)
    for (var i = 0; i < st.visibleCameras.length; i++) {
      var cam = st.visibleCameras[i]
      verify(cam.snapshotPath.indexOf("/assets/preview/") > 0)
      var image = createTemporaryObject(imageComp, this, { source: Model.fileUrlWithVersion(cam.snapshotPath, cam.snapshotTs) })
      compare(image.status, Image.Ready, cam.name)
    }
  }
}
