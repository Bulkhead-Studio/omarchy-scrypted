// Double-buffered camera still view: holds the previous frame on screen while
// the next snapshot decodes asynchronously, then swaps in one frame and drops
// the old texture. Clears both buffers when sourceUrl is empty (zero idle VRAM).
import QtQuick

Item {
  id: still

  property string sourceUrl: ""
  property int fillMode: Image.PreserveAspectCrop
  property int targetWidth: 384
  property int targetHeight: 216

  property bool _frontIsA: true
  readonly property bool ready: imgA.status === Image.Ready || imgB.status === Image.Ready

  function _syncSource() {
    if (sourceUrl === "") {
      imgA.source = ""
      imgB.source = ""
      return
    }
    var front = _frontIsA ? imgA : imgB
    var back = _frontIsA ? imgB : imgA
    if (String(front.source) === sourceUrl && front.status === Image.Ready) return
    if (String(back.source) === sourceUrl && back.status === Image.Loading) return
    back.source = ""
    back.source = sourceUrl
  }

  onSourceUrlChanged: _syncSource()
  Component.onCompleted: _syncSource()

  Image {
    id: imgA
    anchors.fill: parent
    fillMode: still.fillMode
    sourceSize.width: still.targetWidth
    sourceSize.height: still.targetHeight
    asynchronous: still.ready
    cache: false
    visible: still._frontIsA && status === Image.Ready
    onStatusChanged: {
      if (status === Image.Ready && !still._frontIsA) {
        still._frontIsA = true
        imgB.source = ""
      } else if (status === Image.Error && !still._frontIsA) {
        if (String(imgB.source).split("?")[0] !== String(source).split("?")[0]) {
          imgB.source = ""
        }
      }
    }
  }

  Image {
    id: imgB
    anchors.fill: parent
    fillMode: still.fillMode
    sourceSize.width: still.targetWidth
    sourceSize.height: still.targetHeight
    asynchronous: still.ready
    cache: false
    visible: !still._frontIsA && status === Image.Ready
    onStatusChanged: {
      if (status === Image.Ready && still._frontIsA) {
        still._frontIsA = false
        imgA.source = ""
      } else if (status === Image.Error && still._frontIsA) {
        if (String(imgA.source).split("?")[0] !== String(source).split("?")[0]) {
          imgA.source = ""
        }
      }
    }
  }
}
