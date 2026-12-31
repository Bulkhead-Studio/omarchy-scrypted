// Editing a connection or expanding hidden cameras affects only this monitor.
import QtQuick

QtObject {
  id: view
  required property var ctrl
  property bool editingConnection: false
  property bool hiddenExpanded: false
  readonly property bool showConnectionForm: !ctrl.configured || editingConnection
  readonly property var hiddenCameraRows: hiddenExpanded ? ctrl.allCameras.filter(cam => cam.hidden) : []

  function resetSettingsView() {
    editingConnection = false
    hiddenExpanded = false
  }

  property Connections changes: Connections {
    target: view.ctrl
    function onConnectionReset() { view.resetSettingsView() }
    function onHiddenCountChanged() { if (!view.ctrl.hiddenCount) view.hiddenExpanded = false }
  }
}
