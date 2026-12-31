// Native Omarchy bar panel for Scrypted cameras and multi-window mpv PiP.
// Discovery and stills run in scrypted.py; floating PiP windows run in isolated mpv processes via pip.py.
// Zero timers or network polling run while the panel is closed and no PiP windows are active.
import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io
import qs.Ui
import qs.Commons
import qs.Commons as Commons
import "Model.js" as Model

Panel {
  id: root
  moduleName: "studio.bulkhead.scrypted"
  ipcTarget: "studio.bulkhead.scrypted"
  manageIpc: false

  readonly property bool previewMode: moduleName === "preview"
  readonly property string scryptedHelper: decodeURIComponent(Qt.resolvedUrl("scrypted.py").toString().replace(/^file:\/\//, ""))
  readonly property string pipHelper: decodeURIComponent(Qt.resolvedUrl("pip.py").toString().replace(/^file:\/\//, ""))

  // "grid" | "focus" | "settings"
  property string view: "grid"
  property string focusedCameraId: ""

  implicitWidth: icon.implicitWidth
  implicitHeight: icon.implicitHeight

  Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  ScryptedState {
    id: scrypted
    onScryptedRequest: function(job) {
      if (root.previewMode) return
      var args = ["timeout", "-k", "1", "20", "python3", "-B", root.scryptedHelper, job.action]
      if (job.args && job.args.length) args = args.concat(job.args)
      scryptedProc.payload = job.stdin ? JSON.stringify(job.stdin) : ""
      scryptedProc.stdinEnabled = scryptedProc.payload !== ""
      scryptedProc.command = args
      scryptedProc.running = true
    }
    onSnapshotRequest: function(job) {
      if (root.previewMode) return
      var idArg = (job.ids || []).join(",")
      var wArg = String(job.width || 640)
      snapshotProc.command = ["timeout", "-k", "1", "18", "python3", "-B", root.scryptedHelper, "snapshots", idArg, wArg]
      snapshotProc.running = true
    }
    onPipRequest: function(job) {
      if (root.previewMode) return
      var args = ["timeout", "-k", "1", "15", "python3", "-B", root.pipHelper, job.action]
      if (job.args && job.args.length) args = args.concat(job.args)
      pipProc.command = args
      pipProc.running = true
    }
    onNoticeKeyChanged: {
      if (noticeKey !== "") noticeClearTimer.restart()
    }
  }

  function effectiveView() {
    if (!scrypted.configured && scrypted.initialized) return "settings"
    if (view === "focus" && !findVisibleCamera(focusedCameraId)) return "grid"
    return view
  }

  function findVisibleCamera(cameraId) {
    var cams = scrypted.visibleCameras
    for (var i = 0; i < cams.length; i++) {
      if (cams[i].id === String(cameraId)) return cams[i]
    }
    return null
  }

  function openFocus(cameraId) {
    focusedCameraId = String(cameraId)
    view = "focus"
    if (!root.previewMode && scrypted.configured) {
      scrypted.requestSnapshots([focusedCameraId], 960)
    }
  }

  function stepFocus(delta) {
    var cams = scrypted.visibleCameras
    if (cams.length <= 1) return
    var idx = -1
    for (var i = 0; i < cams.length; i++) {
      if (cams[i].id === focusedCameraId) { idx = i; break }
    }
    if (idx < 0) idx = 0
    var nextIdx = (idx + delta + cams.length) % cams.length
    openFocus(cams[nextIdx].id)
  }

  function refreshNow() {
    if (root.previewMode) return
    scrypted.refreshPips(false)
    if (scrypted.configured) {
      scrypted.discover(0)
      triggerSnapshotPull()
    } else {
      scrypted.loadStatus()
    }
  }

  function triggerSnapshotPull() {
    if (root.previewMode || !scrypted.configured) return
    var currentView = effectiveView()
    if (currentView === "focus" && focusedCameraId !== "") {
      scrypted.requestSnapshots([focusedCameraId], 960)
    } else if (currentView === "grid") {
      scrypted.requestSnapshots([], 384)
    }
  }

  function pipByQuery(query, action) {
    if (root.previewMode) return
    var cam = scrypted.matchCamera(query)
    var targetId = cam ? cam.id : Model.sanitizePlainText(query, 64)
    if (!targetId) return
    if (action === "toggle") scrypted.togglePip(targetId)
    else if (action === "close") scrypted.closePip(targetId)
    else if (action === "mute") scrypted.toggleMute(targetId)
    else scrypted.openPip(targetId)
  }

  ShellIpc {
    target: root.ipcTarget
    function open(): void { root.open() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function close(): void { root.close() }
    function toggle(): void { root.toggle() }
    function refresh(): void { root.refreshNow() }
    function pip(query: string): void { root.pipByQuery(query, "toggle") }
    function openPip(query: string): void { root.pipByQuery(query, "open") }
    function closePip(query: string): void { root.pipByQuery(query, "close") }
    function closeAllPips(): void { scrypted.closeAllPips() }
    function toggleMute(query: string): void { root.pipByQuery(query, "mute") }
  }

  Process {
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
      var data
      try { data = JSON.parse(scryptedOut.text) }
      catch (err) { data = { status: "error" } }
      var wasUnconfigured = !scrypted.configured
      scrypted.finishScrypted(data)
      if (root.opened && scrypted.configured) {
        if (wasUnconfigured) root.view = "grid"
        if (data && data.status === "ok" && Array.isArray(data.cameras) && data.cameras.length > 0) {
          root.triggerSnapshotPull()
        }
      }
    }
  }

  Process {
    id: snapshotProc
    stdout: StdioCollector { id: snapshotOut }
    onExited: {
      var data
      try { data = JSON.parse(snapshotOut.text) }
      catch (err) { data = { status: "error" } }
      scrypted.finishSnapshots(data)
    }
  }

  Process {
    id: pipProc
    stdout: StdioCollector { id: pipOut }
    onExited: {
      var data
      try { data = JSON.parse(pipOut.text) }
      catch (err) { data = { status: "error" } }
      scrypted.finishPip(data)
    }
  }

  // Runs ONLY while the popup is open and displaying cameras.
  Timer {
    id: snapshotTimer
    interval: root.effectiveView() === "focus"
      ? Math.max(1500, Math.min(scrypted.refreshSeconds * 1000, 2000))
      : Math.max(1000, scrypted.refreshSeconds * 1000)
    repeat: true
    running: !root.previewMode
      && root.opened
      && scrypted.configured
      && scrypted.refreshSeconds > 0
      && root.effectiveView() !== "settings"
    onTriggered: root.triggerSnapshotPull()
  }

  // Runs ONLY while one or more mpv PiP windows are open so closing a window externally clears the bar badge.
  Timer {
    id: pipWatchTimer
    interval: 8000
    repeat: true
    running: !root.previewMode && scrypted.activePipCount > 0
    onTriggered: scrypted.refreshPips(!root.opened)
  }

  Timer {
    id: noticeClearTimer
    interval: 3500
    repeat: false
    onTriggered: scrypted.noticeKey = ""
  }

  Component.onCompleted: {
    if (root.previewMode) {
      scrypted.loadPreviewMock()
    } else {
      scrypted.loadStatus()
    }
  }

  onOpenedChanged: {
    if (!opened) {
      scrypted.resetSettingsView()
      return
    }
    if (root.previewMode) return
    scrypted.statusCode = "ok"
    scrypted.refreshPips(false)
    if (scrypted.configured) {
      scrypted.discover(60)
    } else {
      scrypted.loadStatus()
    }
  }

  BarIconButton {
    id: icon
    anchors.fill: parent
    bar: root.bar
    text: "󰞮"
    // A vertical bar has no room beside the icon; the active color still marks open PiPs there.
    labelText: scrypted.activePipCount > 0 && !vertical ? Commons.I18n.formatNumber(scrypted.activePipCount) : ""
    active: scrypted.activePipCount > 0
    activeColor: Commons.Color.accent
    tooltipText: {
      if (!scrypted.configured || scrypted.visibleCameras.length === 0) {
        return Model.sanitizeTooltip(strings.t("tooltipIdle"))
      }
      var onlineStr = strings.tn("onlineCount", scrypted.onlineCount).arg(Commons.I18n.formatNumber(scrypted.onlineCount))
      if (scrypted.activePipCount > 0) {
        var pipStr = strings.tn("pipCount", scrypted.activePipCount).arg(Commons.I18n.formatNumber(scrypted.activePipCount))
        return Model.sanitizeTooltip(strings.t("tooltipWithPip").arg(onlineStr).arg(pipStr))
      }
      return Model.sanitizeTooltip(strings.t("tooltipSummary").arg(onlineStr))
    }
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton) {
        if (root.opened) root.refreshNow()
        else root.open()
      } else {
        root.toggle()
      }
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: icon
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(
      root.effectiveView() === "settings" ? Style.space(430) : Style.space(520)
    )
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight)

    content: Item {
      id: bodyRoot
      width: parent.width
      implicitHeight: Math.min(bodyCol.implicitHeight, Style.space(640))

      readonly property int gap: Style.space(8)
      readonly property string activeView: root.effectiveView()
      readonly property var focusedCam: root.findVisibleCamera(root.focusedCameraId)
      readonly property var focusedPip: focusedCam ? scrypted.pipFor(focusedCam.id) : null
      readonly property int cardRadius: Math.max(Style.space(6), Math.min(Style.cornerRadius, Style.space(12)))

      onActiveViewChanged: {
        if (activeView !== "settings") scrypted.resetSettingsView()
        scroll.contentY = 0
      }

      Keys.onPressed: function(event) {
        if (event.key === Qt.Key_Escape) {
          if (scrypted.editingConnection) scrypted.editingConnection = false
          else if (activeView === "focus") root.view = "grid"
          else if (activeView === "settings" && scrypted.configured) root.view = "grid"
          else root.close()
          event.accepted = true
          return
        }
        // Ignore single-key shortcuts when typing in a Settings text field.
        if (activeView === "settings") return

        if (event.key === Qt.Key_R && event.modifiers === Qt.NoModifier) {
          root.refreshNow()
          event.accepted = true
          return
        }
        if (activeView === "focus" && focusedCam) {
          var rk = Util.readingKey(event)
          if (rk === Qt.Key_Left) {
            root.stepFocus(-1)
            event.accepted = true
            return
          }
          if (rk === Qt.Key_Right) {
            root.stepFocus(1)
            event.accepted = true
            return
          }
          if (event.key === Qt.Key_P && event.modifiers === Qt.NoModifier) {
            scrypted.togglePip(focusedCam.id)
            event.accepted = true
            return
          }
          if (event.key === Qt.Key_M && event.modifiers === Qt.NoModifier && focusedPip) {
            scrypted.toggleMute(focusedCam.id)
            event.accepted = true
            return
          }
        }
        if (event.key >= Qt.Key_1 && event.key <= Qt.Key_9 && event.modifiers === Qt.NoModifier) {
          var idx = event.key - Qt.Key_1
          if (idx < scrypted.visibleCameras.length) {
            root.openFocus(scrypted.visibleCameras[idx].id)
            event.accepted = true
          }
        }
      }

      component PlainText: Text {
        textFormat: Text.PlainText
        font.family: Style.font.family
        font.pixelSize: Style.font.body
        color: Commons.Color.popups.text
      }

      component IconAction: Button {
        focusable: true
        horizontalPadding: Style.space(6)
        width: Style.space(32)
        height: Style.space(32)
        Accessible.name: Model.sanitizeTooltip(tooltipText || text)
      }

      component SettingsButton: Button {
        required property string chevron
        width: parent.width
        focusable: true
        leftAlign: true
        Accessible.role: Accessible.Button
        Accessible.name: text
        PlainText {
          anchors.right: parent.right
          anchors.rightMargin: Style.space(8)
          anchors.verticalCenter: parent.verticalCenter
          font.pixelSize: Style.font.icon
          text: parent.chevron
        }
      }

      component PipMenu: Dropdown {
        width: (parent.width - parent.spacing) / 2
        rowHeight: Style.space(32)
        // KeyboardPanel retains its content across opens, including popups.
        enabled: root.opened && visible
        onEnabledChanged: if (!enabled) close()
      }

      Flickable {
        id: scroll
        anchors.fill: parent
        contentWidth: width
        contentHeight: bodyCol.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
          id: bodyCol
          width: scroll.width
          spacing: Style.space(10)

          // --- Top Header ---
          Row {
            id: headerRow
            width: parent.width
            spacing: bodyRoot.gap

            Row {
              id: titleGroup
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(8)
              width: Math.max(Style.space(100), parent.width - headerActions.implicitWidth - bodyRoot.gap)

              PlainText {
                anchors.verticalCenter: parent.verticalCenter
                text: "󰞮"
                font.pixelSize: Style.font.title
                color: scrypted.activePipCount > 0 ? Commons.Color.accent : Commons.Color.popups.text
              }

              PlainText {
                anchors.verticalCenter: parent.verticalCenter
                text: strings.t("title")
                font.pixelSize: Style.font.subtitle
                font.bold: true
                elide: Text.ElideRight
              }

              Rectangle {
                visible: scrypted.configured && scrypted.route !== ""
                anchors.verticalCenter: parent.verticalCenter
                radius: height / 2
                height: Style.space(20)
                width: routeText.implicitWidth + Style.space(12)
                color: Qt.alpha(Commons.Color.popups.text, 0.12)

                PlainText {
                  id: routeText
                  anchors.centerIn: parent
                  text: scrypted.route === "fallback" ? strings.t("routeFallback") : strings.t("routePrimary")
                  font.pixelSize: Style.font.caption
                  opacity: 0.9
                }
              }

              Rectangle {
                visible: scrypted.activePipCount > 0
                anchors.verticalCenter: parent.verticalCenter
                radius: height / 2
                height: Style.space(20)
                width: pipPillText.implicitWidth + Style.space(12)
                color: Qt.alpha(Commons.Color.accent, 0.22)
                border.width: 1
                border.color: Qt.alpha(Commons.Color.accent, 0.65)

                PlainText {
                  id: pipPillText
                  anchors.centerIn: parent
                  text: strings.tn("pipCount", scrypted.activePipCount).arg(Commons.I18n.formatNumber(scrypted.activePipCount))
                  font.pixelSize: Style.font.caption
                  font.bold: true
                  color: Commons.Color.accent
                }
              }
            }

            Row {
              id: headerActions
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(4)

              IconAction {
                visible: scrypted.activePipCount > 0
                iconText: "󰅖"
                tooltipText: Model.sanitizeTooltip(strings.t("closeAllPips"))
                foreground: Commons.Color.accent
                onClicked: scrypted.closeAllPips()
              }

              IconAction {
                visible: scrypted.configured
                iconText: "󰑐"
                iconSpinning: scrypted.busy || scrypted.snapshotBusy
                tooltipText: Model.sanitizeTooltip(strings.t("refresh"))
                onClicked: root.refreshNow()
              }

              IconAction {
                readonly property bool inSettings: bodyRoot.activeView === "settings"
                visible: scrypted.configured
                width: inSettings ? implicitWidth : Style.space(32)
                iconText: inSettings ? (Commons.I18n.rightToLeft ? "󰁔" : "󰁍") : "󰒓"
                text: inSettings ? strings.t("sectionCameras") : ""
                foreground: inSettings ? Commons.Color.accent : Commons.Color.foreground
                tooltipText: Model.sanitizeTooltip(strings.t(inSettings ? "back" : "settings"))
                onClicked: root.view = inSettings ? "grid" : "settings"
              }
            }
          }

          // --- Status / Error Banner ---
          Rectangle {
            visible: scrypted.statusCode !== "ok" && scrypted.statusCode !== "unconfigured"
            width: parent.width
            height: errRow.implicitHeight + Style.space(14)
            radius: Math.min(bodyRoot.cardRadius, Style.space(8))
            color: Qt.alpha("#e06c75", 0.16)
            border.width: 1
            border.color: Qt.alpha("#e06c75", 0.55)

            Row {
              id: errRow
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.margins: Style.space(8)
              spacing: Style.space(8)

              PlainText {
                text: "󰀨"
                color: "#e06c75"
                font.pixelSize: Style.font.body
                anchors.verticalCenter: parent.verticalCenter
              }
              PlainText {
                width: parent.width - Style.space(26)
                wrapMode: Text.Wrap
                font.pixelSize: Style.font.bodySmall
                text: {
                  var key = "err." + scrypted.statusCode
                  var translated = strings.t(key)
                  return translated === key ? strings.t("err.error") : translated
                }
              }
            }
          }

          // --- Transient Confirmation Banner ---
          Rectangle {
            visible: scrypted.noticeKey !== ""
            width: parent.width
            height: noticeRow.implicitHeight + Style.space(12)
            radius: Math.min(bodyRoot.cardRadius, Style.space(8))
            color: Qt.alpha(Commons.Color.accent, 0.15)
            border.width: 1
            border.color: Qt.alpha(Commons.Color.accent, 0.5)

            Row {
              id: noticeRow
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.margins: Style.space(8)
              spacing: Style.space(8)

              PlainText {
                text: "󰄬"
                color: Commons.Color.accent
                anchors.verticalCenter: parent.verticalCenter
              }
              PlainText {
                width: parent.width - Style.space(24)
                font.pixelSize: Style.font.bodySmall
                text: scrypted.noticeKey !== "" ? strings.t(scrypted.noticeKey) : ""
              }
            }
          }

          PanelSeparator {}

          // =================================================================
          // VIEW 1: CAMERA GRID
          // =================================================================
          Column {
            visible: bodyRoot.activeView === "grid"
            width: parent.width
            spacing: Style.space(10)

            PlainText {
              visible: scrypted.visibleCameras.length === 0
              width: parent.width
              wrapMode: Text.Wrap
              opacity: 0.78
              text: scrypted.allCameras.length > 0 ? strings.t("allHidden") : strings.t("noCameras")
            }

            Grid {
              id: camGrid
              visible: scrypted.visibleCameras.length > 0
              width: parent.width
              columns: scrypted.visibleCameras.length === 1 ? 1 : 2
              columnSpacing: bodyRoot.gap
              rowSpacing: bodyRoot.gap

              readonly property real tileWidth: columns === 1
                ? width
                : Math.floor((width - columnSpacing) / 2)
              readonly property real tileHeight: Math.round(tileWidth * 9 / 16)

              Repeater {
                model: scrypted.visibleCameras
                delegate: Rectangle {
                  id: tile
                  required property var modelData
                  required property int index

                  readonly property var pipInfo: scrypted.pipFor(modelData.id)
                  readonly property bool pipOpen: pipInfo !== null
                  readonly property string imageSource: Model.fileUrlWithVersion(modelData.snapshotPath, modelData.snapshotTs)

                  width: camGrid.tileWidth
                  height: camGrid.tileHeight
                  radius: bodyRoot.cardRadius
                  clip: true
                  color: Qt.alpha(Commons.Color.background, 0.72)
                  border.width: pipOpen ? 2 : 1
                  border.color: pipOpen
                    ? Commons.Color.accent
                    : (tileMouse.containsMouse ? Qt.alpha(Commons.Color.popups.text, 0.4) : Qt.alpha(Commons.Color.popups.text, 0.16))

                  // Snapshot preview (released when panel closes so zero VRAM is retained idle)
                  Image {
                    id: thumb
                    anchors.fill: parent
                    source: root.opened ? tile.imageSource : ""
                    sourceSize.width: Math.max(192, Math.round(tile.width))
                    sourceSize.height: Math.max(108, Math.round(tile.height))
                    fillMode: Image.PreserveAspectCrop
                    asynchronous: true
                    cache: false
                    visible: status === Image.Ready
                  }

                  // Placeholder while waiting for first still or when offline
                  Column {
                    anchors.centerIn: parent
                    spacing: Style.space(4)
                    visible: thumb.status !== Image.Ready

                    PlainText {
                      anchors.horizontalCenter: parent.horizontalCenter
                      text: tile.modelData.online ? "󰕧" : "󰕨"
                      font.pixelSize: Style.font.display
                      opacity: 0.35
                    }
                    PlainText {
                      anchors.horizontalCenter: parent.horizontalCenter
                      text: tile.modelData.online ? tile.modelData.resolution : strings.t("offline")
                      font.pixelSize: Style.font.caption
                      opacity: 0.55
                    }
                  }

                  // Click preview to open Focus View
                  MouseArea {
                    id: tileMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.openFocus(tile.modelData.id)
                  }

                  // Top-left camera name + live status dot
                  Rectangle {
                    anchors.top: parent.top
                    anchors.left: parent.left
                    anchors.margins: Style.space(6)
                    radius: Style.space(6)
                    height: Style.space(22)
                    width: Math.min(parent.width - Style.space(58), nameRow.implicitWidth + Style.space(12))
                    color: Qt.alpha("#0b0d12", 0.72)

                    Row {
                      id: nameRow
                      anchors.fill: parent
                      anchors.leftMargin: Style.space(6)
                      anchors.rightMargin: Style.space(6)
                      spacing: Style.space(5)

                      Rectangle {
                        width: Style.space(7)
                        height: Style.space(7)
                        radius: width / 2
                        anchors.verticalCenter: parent.verticalCenter
                        color: tile.modelData.online ? "#5cc99b" : "#e06c75"
                      }

                      PlainText {
                        anchors.verticalCenter: parent.verticalCenter
                        width: Math.min(implicitWidth, tile.width - Style.space(90))
                        elide: Text.ElideRight
                        font.pixelSize: Style.font.caption
                        font.bold: true
                        color: "#f2f4f8"
                        text: tile.modelData.name
                      }

                      PlainText {
                        visible: tile.modelData.motionDetected
                        anchors.verticalCenter: parent.verticalCenter
                        text: "󰶑"
                        font.pixelSize: Style.font.caption
                        color: "#e5b567"
                      }
                    }
                  }

                  // Top-right PiP active pill
                  Rectangle {
                    visible: tile.pipOpen
                    anchors.top: parent.top
                    anchors.right: parent.right
                    anchors.margins: Style.space(6)
                    radius: Style.space(6)
                    height: Style.space(22)
                    width: pipTagText.implicitWidth + Style.space(10)
                    color: Commons.Color.accent

                    PlainText {
                      id: pipTagText
                      anchors.centerIn: parent
                      font.pixelSize: Style.font.caption
                      font.bold: true
                      color: "#0b0d12"
                      text: strings.t("pip")
                    }
                  }

                  // Bottom strip: resolution + quick PiP & mute buttons
                  Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    height: Style.space(32)
                    color: Qt.alpha("#0b0d12", 0.72)

                    PlainText {
                      anchors.left: parent.left
                      anchors.leftMargin: Style.space(8)
                      anchors.verticalCenter: parent.verticalCenter
                      font.pixelSize: Style.font.caption
                      color: "#d4dae6"
                      text: tile.modelData.online
                        ? (tile.modelData.resolution || (tile.modelData.rtspReachable ? strings.t("modeRtsp") : strings.t("modeSnapshot")))
                        : strings.t("offline")
                    }

                    Row {
                      anchors.right: parent.right
                      anchors.rightMargin: Style.space(4)
                      anchors.verticalCenter: parent.verticalCenter
                      spacing: Style.space(2)

                      IconAction {
                        visible: tile.pipOpen
                        width: Style.space(26)
                        height: Style.space(26)
                        iconText: tile.pipInfo && tile.pipInfo.muted ? "󰖁" : "󰕾"
                        foreground: tile.pipInfo && !tile.pipInfo.muted ? Commons.Color.accent : "#f2f4f8"
                        tooltipText: Model.sanitizeTooltip(
                          strings.t(tile.pipInfo && tile.pipInfo.muted ? "unmutePip" : "mutePip")
                        )
                        onClicked: scrypted.toggleMute(tile.modelData.id)
                      }

                      IconAction {
                        width: Style.space(26)
                        height: Style.space(26)
                        iconText: "󰹗"
                        selected: tile.pipOpen
                        foreground: tile.pipOpen ? Commons.Color.accent : "#f2f4f8"
                        tooltipText: Model.sanitizeTooltip(
                          strings.t(tile.pipOpen ? "closePip" : "openPip")
                        )
                        onClicked: scrypted.togglePip(tile.modelData.id)
                      }
                    }
                  }
                }
              }
            }

            Button {
              visible: scrypted.hiddenCount > 0
              width: parent.width
              focusable: true
              text: strings.tn("hiddenNote", scrypted.hiddenCount).arg(Commons.I18n.formatNumber(scrypted.hiddenCount))
              onClicked: {
                root.view = "settings"
                scrypted.hiddenExpanded = true
              }
            }
          }

          // =================================================================
          // VIEW 2: FOCUSED SINGLE CAMERA
          // =================================================================
          Column {
            visible: bodyRoot.activeView === "focus" && bodyRoot.focusedCam !== null
            width: parent.width
            spacing: Style.space(10)

            Row {
              width: parent.width
              spacing: bodyRoot.gap

              IconAction {
                id: backBtn
                iconText: Commons.I18n.rightToLeft ? "󰅂" : "󰁍"
                tooltipText: Model.sanitizeTooltip(strings.t("back"))
                onClicked: root.view = "grid"
              }

              Column {
                anchors.verticalCenter: parent.verticalCenter
                width: Math.max(Style.space(100), parent.width - backBtn.width - focusNav.implicitWidth - 2 * bodyRoot.gap)
                spacing: Style.space(2)

                PlainText {
                  width: parent.width
                  elide: Text.ElideRight
                  font.bold: true
                  text: bodyRoot.focusedCam ? bodyRoot.focusedCam.name : ""
                }

                PlainText {
                  width: parent.width
                  elide: Text.ElideRight
                  font.pixelSize: Style.font.caption
                  opacity: 0.75
                  text: {
                    if (!bodyRoot.focusedCam) return ""
                    var parts = [bodyRoot.focusedCam.online ? strings.t("online") : strings.t("offline")]
                    if (bodyRoot.focusedCam.resolution) parts.push(bodyRoot.focusedCam.resolution)
                    if (bodyRoot.focusedCam.codec) parts.push(bodyRoot.focusedCam.codec)
                    parts.push(bodyRoot.focusedCam.rtspReachable ? strings.t("modeRtsp") : strings.t("modeSnapshot"))
                    return parts.join(" · ")
                  }
                }
              }

              Row {
                id: focusNav
                visible: scrypted.visibleCameras.length > 1
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(4)

                IconAction {
                  iconText: Commons.I18n.rightToLeft ? "󰅂" : "󰅁"
                  tooltipText: Model.sanitizeTooltip(strings.t("prevCamera"))
                  onClicked: root.stepFocus(-1)
                }
                IconAction {
                  iconText: Commons.I18n.rightToLeft ? "󰅁" : "󰅂"
                  tooltipText: Model.sanitizeTooltip(strings.t("nextCamera"))
                  onClicked: root.stepFocus(1)
                }
              }
            }

            // Large 16:9 preview frame
            Rectangle {
              width: parent.width
              height: Math.round(width * 9 / 16)
              radius: bodyRoot.cardRadius
              clip: true
              color: Qt.alpha(Commons.Color.background, 0.75)
              border.width: bodyRoot.focusedPip ? 2 : 1
              border.color: bodyRoot.focusedPip ? Commons.Color.accent : Qt.alpha(Commons.Color.popups.text, 0.18)

              Image {
                id: focusImg
                anchors.fill: parent
                source: root.opened && bodyRoot.focusedCam
                  ? Model.fileUrlWithVersion(bodyRoot.focusedCam.snapshotPath, bodyRoot.focusedCam.snapshotTs)
                  : ""
                sourceSize.width: Math.max(480, Math.round(width))
                sourceSize.height: Math.max(270, Math.round(height))
                fillMode: Image.PreserveAspectFit
                asynchronous: true
                cache: false
                visible: status === Image.Ready
              }

              Column {
                anchors.centerIn: parent
                spacing: Style.space(6)
                visible: focusImg.status !== Image.Ready

                PlainText {
                  anchors.horizontalCenter: parent.horizontalCenter
                  text: bodyRoot.focusedCam && bodyRoot.focusedCam.online ? "󰕧" : "󰕨"
                  font.pixelSize: Style.font.display
                  opacity: 0.35
                }
                PlainText {
                  anchors.horizontalCenter: parent.horizontalCenter
                  font.pixelSize: Style.font.bodySmall
                  opacity: 0.6
                  text: bodyRoot.focusedCam && bodyRoot.focusedCam.online ? strings.t("refresh") : strings.t("offline")
                }
              }
            }

            // Focus action controls
            Row {
              width: parent.width
              spacing: bodyRoot.gap

              Button {
                focusable: true
                bordered: true
                selected: bodyRoot.focusedPip !== null
                width: parent.width - (bodyRoot.focusedPip ? (muteBtn.width + fsBtn.width + 2 * bodyRoot.gap) : 0) - snapBtn.width - bodyRoot.gap
                height: Style.space(34)
                iconText: "󰹗"
                text: strings.t(bodyRoot.focusedPip ? "closePip" : "openPip")
                onClicked: if (bodyRoot.focusedCam) scrypted.togglePip(bodyRoot.focusedCam.id)
              }

              IconAction {
                id: muteBtn
                visible: bodyRoot.focusedPip !== null
                height: Style.space(34)
                width: Style.space(36)
                bordered: true
                iconText: bodyRoot.focusedPip && bodyRoot.focusedPip.muted ? "󰖁" : "󰕾"
                foreground: bodyRoot.focusedPip && !bodyRoot.focusedPip.muted ? Commons.Color.accent : Commons.Color.popups.text
                tooltipText: Model.sanitizeTooltip(
                  strings.t(bodyRoot.focusedPip && bodyRoot.focusedPip.muted ? "unmutePip" : "mutePip")
                )
                onClicked: if (bodyRoot.focusedCam) scrypted.toggleMute(bodyRoot.focusedCam.id)
              }

              IconAction {
                id: fsBtn
                visible: bodyRoot.focusedPip !== null
                height: Style.space(34)
                width: Style.space(36)
                bordered: true
                iconText: "󰊓"
                tooltipText: Model.sanitizeTooltip(strings.t("fullscreenPip"))
                onClicked: if (bodyRoot.focusedCam) scrypted.toggleFullscreen(bodyRoot.focusedCam.id)
              }

              IconAction {
                id: snapBtn
                height: Style.space(34)
                width: Style.space(36)
                bordered: true
                iconText: "󰄀"
                tooltipText: Model.sanitizeTooltip(strings.t("saveSnapshot"))
                onClicked: if (bodyRoot.focusedCam) scrypted.saveSnapshot(bodyRoot.focusedCam.id)
              }
            }
          }

          // =================================================================
          // VIEW 3: SETTINGS & SETUP
          // =================================================================
          Column {
            visible: bodyRoot.activeView === "settings" && !scrypted.showConnectionForm
            width: parent.width
            spacing: bodyRoot.gap

            PlainText {
              text: strings.t("sectionPip")
              font.bold: true
              font.pixelSize: Style.font.bodySmall
              opacity: 0.8
            }

            Row {
              width: parent.width
              spacing: bodyRoot.gap

              PipMenu {
                label: strings.t("pipSize")
                Binding on value { value: scrypted.pipSize }
                options: [
                  { value: "small", label: strings.t("sizeSmall") },
                  { value: "medium", label: strings.t("sizeMedium") },
                  { value: "large", label: strings.t("sizeLarge") }
                ]
                onChanged: size => scrypted.savePreferences({ pipSize: size }, true)
              }

              PipMenu {
                label: strings.t("pipCorner")
                Binding on value { value: scrypted.pipCorner }
                options: [
                  { value: "top-left", label: strings.t("cornerTopLeft") },
                  { value: "top-right", label: strings.t("cornerTopRight") },
                  { value: "bottom-left", label: strings.t("cornerBottomLeft") },
                  { value: "bottom-right", label: strings.t("cornerBottomRight") }
                ]
                onChanged: corner => scrypted.savePreferences({ pipCorner: corner }, true)
              }
            }

            // Start muted toggle
            Item {
              width: parent.width
              height: Style.space(28)

              PlainText {
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                font.pixelSize: Style.font.bodySmall
                text: strings.t("openWithAudio")
              }

              ToggleSwitch {
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                checked: scrypted.openWithAudio
                onToggled: scrypted.savePreferences({ openWithAudio: !scrypted.openWithAudio }, false)
              }
            }

            // Panel still refresh cadence
            Column {
              width: parent.width
              spacing: Style.space(4)

              PlainText {
                font.pixelSize: Style.font.bodySmall
                text: strings.t("refreshInterval")
              }

              Row {
                width: parent.width
                spacing: Style.space(6)
                Repeater {
                  model: [0, 2, 3, 5, 10]
                  delegate: Button {
                    required property int modelData
                    focusable: true
                    bordered: true
                    width: (parent.width - 4 * Style.space(6)) / 5
                    height: Style.space(28)
                    selected: scrypted.refreshSeconds === modelData
                    text: modelData === 0
                      ? strings.t("refreshOff")
                      : strings.t("refreshSeconds").arg(Commons.I18n.formatNumber(modelData))
                    onClicked: scrypted.savePreferences({ refreshSeconds: modelData }, false)
                  }
                }
              }
            }

            PanelSeparator {}

            // --- Camera visibility & pin management ---
            PlainText {
              visible: scrypted.allCameras.length > 0
              text: strings.t("sectionCameras")
              font.bold: true
              font.pixelSize: Style.font.bodySmall
              opacity: 0.8
            }

            Column {
              visible: scrypted.allCameras.length > 0
              width: parent.width
              spacing: Style.space(4)

              Component {
                id: cameraRow
                Row {
                  required property var modelData
                  width: parent.width
                  spacing: Style.space(6)

                  Rectangle {
                    width: Style.space(7)
                    height: Style.space(7)
                    radius: width / 2
                    anchors.verticalCenter: parent.verticalCenter
                    color: modelData.online ? "#5cc99b" : "#e06c75"
                  }

                  PlainText {
                    anchors.verticalCenter: parent.verticalCenter
                    width: parent.width - Style.space(86)
                    elide: Text.ElideRight
                    font.pixelSize: Style.font.bodySmall
                    opacity: modelData.hidden ? 0.45 : 1.0
                    text: modelData.resolution
                      ? (modelData.name + " · " + modelData.resolution)
                      : modelData.name
                  }

                  IconAction {
                    width: Style.space(28)
                    height: Style.space(28)
                    iconText: modelData.pinned ? "󰐃" : "󰐄"
                    selected: modelData.pinned
                    tooltipText: Model.sanitizeTooltip(
                      strings.t(modelData.pinned ? "unpinCamera" : "pinCamera")
                    )
                    onClicked: scrypted.togglePinned(modelData.id)
                  }

                  IconAction {
                    width: Style.space(28)
                    height: Style.space(28)
                    iconText: modelData.hidden ? "󰈉" : "󰈈"
                    tooltipText: Model.sanitizeTooltip(
                      strings.t(modelData.hidden ? "showCamera" : "hideCamera")
                    )
                    onClicked: scrypted.toggleHidden(modelData.id)
                  }
                }
              }

              Repeater {
                model: scrypted.visibleCameras
                delegate: cameraRow
              }

              SettingsButton {
                visible: scrypted.hiddenCount > 0
                height: Style.space(28)
                fontSize: Style.font.bodySmall
                foreground: Qt.alpha(Commons.Color.popups.text, 0.8)
                text: strings.tn("hiddenCameras", scrypted.hiddenCount).arg(Commons.I18n.formatNumber(scrypted.hiddenCount))
                chevron: scrypted.hiddenExpanded ? "󰅃" : "󰅀"
                Accessible.expandable: true
                Accessible.expanded: scrypted.hiddenExpanded
                onClicked: scrypted.hiddenExpanded = !scrypted.hiddenExpanded
              }

              Repeater {
                model: scrypted.hiddenCameraRows
                delegate: cameraRow
              }
            }

            PanelSeparator { visible: scrypted.allCameras.length > 0 }

            SettingsButton {
              height: Style.space(34)
              bordered: true
              iconText: "󰒋"
              text: strings.t("sectionServer")
              chevron: Commons.I18n.rightToLeft ? "󰅁" : "󰅂"
              onClicked: scrypted.editingConnection = true
            }
          }

          // Destroy drafts (including a revealed password) when leaving the form.
          Loader {
            active: root.opened && bodyRoot.activeView === "settings" && scrypted.showConnectionForm
            onActiveChanged: scroll.contentY = 0
            visible: active
            width: parent.width
            sourceComponent: Column {
              spacing: bodyRoot.gap

              Row {
                spacing: bodyRoot.gap

                IconAction {
                  visible: scrypted.configured
                  iconText: Commons.I18n.rightToLeft ? "󰁔" : "󰁍"
                  tooltipText: Model.sanitizeTooltip(strings.t("backToSettings"))
                  onClicked: scrypted.editingConnection = false
                }

                PlainText {
                  anchors.verticalCenter: parent.verticalCenter
                  text: strings.t(scrypted.configured ? "sectionServer" : "setupTitle")
                  font.bold: true
                  font.pixelSize: Style.font.subtitle
                }
              }

              PlainText {
                visible: !scrypted.configured
                width: parent.width
                wrapMode: Text.Wrap
                font.pixelSize: Style.font.bodySmall
                opacity: 0.78
                text: strings.t("setupHint")
              }

              Column {
                width: parent.width
                spacing: Style.space(4)
                PlainText { font.pixelSize: Style.font.caption; opacity: 0.8; text: strings.t("primaryUrl") }
                TextField {
                  id: primaryField
                  text: scrypted.primaryUrl
                  width: parent.width
                  placeholderText: strings.t("primaryUrlPlaceholder")
                  maximumLength: 256
                }
              }

              Column {
                width: parent.width
                spacing: Style.space(4)
                PlainText { font.pixelSize: Style.font.caption; opacity: 0.8; text: strings.t("fallbackUrl") }
                TextField {
                  id: fallbackField
                  text: scrypted.fallbackUrl
                  width: parent.width
                  placeholderText: strings.t("fallbackUrlPlaceholder")
                  maximumLength: 256
                }
              }

              Column {
                width: parent.width
                spacing: Style.space(4)
                PlainText { font.pixelSize: Style.font.caption; opacity: 0.8; text: strings.t("username") }
                TextField {
                  id: usernameField
                  text: scrypted.username
                  width: parent.width
                  maximumLength: 64
                }
              }

              Column {
                width: parent.width
                spacing: Style.space(4)
                PlainText { font.pixelSize: Style.font.caption; opacity: 0.8; text: strings.t("password") }
                Row {
                  width: parent.width
                  spacing: Style.space(6)
                  TextField {
                    id: passwordField
                    width: parent.width - revealBtn.width - Style.space(6)
                    password: true
                    // Reading font.pixelSize in the kit's spacing binding loops on the first keystroke.
                    font.letterSpacing: !revealed && text.length ? Math.round(Style.font.body * 0.25) : 0
                    placeholderText: scrypted.hasPassword ? strings.t("passwordSaved") : ""
                    maximumLength: 256
                    onAccepted: if (connectBtn.enabled) connectBtn.clicked()
                  }
                  IconAction {
                    id: revealBtn
                    iconText: passwordField.revealed ? "󰈉" : "󰈈"
                    tooltipText: Model.sanitizeTooltip(
                      strings.t(passwordField.revealed ? "hidePassword" : "showPassword")
                    )
                    onClicked: passwordField.revealed = !passwordField.revealed
                  }
                }
              }

              Item {
                width: parent.width
                height: Style.space(28)

                PlainText {
                  anchors.left: parent.left
                  anchors.verticalCenter: parent.verticalCenter
                  font.pixelSize: Style.font.bodySmall
                  text: strings.t("allowSelfSigned")
                }

                ToggleSwitch {
                  id: selfSignedToggle
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  checked: scrypted.allowSelfSigned
                  onToggled: checked = !checked
                }
              }

              PlainText {
                width: parent.width
                wrapMode: Text.Wrap
                font.pixelSize: Style.font.caption
                opacity: 0.68
                text: strings.t("selfSignedHint")
              }

              Row {
                width: parent.width
                spacing: bodyRoot.gap

                Button {
                  id: connectBtn
                  focusable: true
                  bordered: true
                  selected: true
                  width: scrypted.configured ? (parent.width - signOutBtn.width - bodyRoot.gap) : parent.width
                  height: Style.space(34)
                  enabled: !scrypted.busy
                    && Model.isValidUrlDraft(primaryField.text)
                    && (fallbackField.text.trim() === "" || Model.isValidUrlDraft(fallbackField.text))
                    && usernameField.text.trim() !== ""
                    && (passwordField.text !== "" || scrypted.hasPassword)
                  text: scrypted.busy
                    ? strings.t("connecting")
                    : strings.t(scrypted.configured ? "saveConnection" : "connect")
                  onClicked: {
                    scrypted.configure({
                      primaryUrl: primaryField.text.trim(),
                      fallbackUrl: fallbackField.text.trim(),
                      username: usernameField.text.trim(),
                      password: passwordField.text,
                      allowSelfSigned: selfSignedToggle.checked
                    })
                    passwordField.text = ""
                    passwordField.revealed = false
                  }
                }

                Button {
                  id: signOutBtn
                  visible: scrypted.configured
                  height: Style.space(34)
                  width: Math.max(Style.space(90), implicitWidth)
                  bordered: true
                  focusable: true
                  text: strings.t("signOut")
                  onClicked: {
                    scrypted.signOut()
                    passwordField.text = ""
                    passwordField.revealed = false
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
