.pragma library

function sanitizePlainText(value, maxLen) {
  var limit = maxLen && maxLen > 0 ? maxLen : 96
  var text = String(value === undefined || value === null ? "" : value)
  text = text.replace(/[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]/g, " ")
  text = text.replace(/<[^>]*>/g, "")
  text = text.replace(/[<>]/g, "")
  text = text.replace(/\s+/g, " ").trim()
  if (text.length > limit) text = text.slice(0, limit).trim()
  return text
}

function sanitizeTooltip(value, maxLen) {
  var text = sanitizePlainText(value, maxLen || 120)
  return text.replace(/&/g, "and")
}

function shortResolution(raw) {
  var text = sanitizePlainText(raw, 48)
  if (!text) return ""
  var m = text.match(/(\d{3,4})\s*[x×]\s*(\d{3,4})/i)
  if (!m) return text
  return m[1] + "\u00d7" + m[2]
}

function fileUrlWithVersion(path, version) {
  if (!path) return ""
  var raw = String(path)
  if (raw.charAt(0) !== "/") return ""
  var encoded = encodeURI(raw).replace(/#/g, "%23").replace(/\?/g, "%3F")
  var url = "file://" + encoded
  if (version && Number(version) > 0) url += "?v=" + String(Number(version))
  return url
}

function isValidUrlDraft(raw) {
  var text = String(raw || "").trim()
  if (!text || text.length > 256) return false
  if (/[\x00-\x1f\x7f\s<>]/.test(text)) return false
  if (text.indexOf("@") !== -1) return false
  var normalized = text.indexOf("://") === -1 ? ("https://" + text) : text
  return /^https:\/\/(?:\[[0-9A-Fa-f:]+\]|[A-Za-z0-9.-]+)(?::\d{1,5})?(?:\/[^\s?#;]*)?$/i.test(normalized)
}

function indexOfId(list, id) {
  if (!list || !list.length) return -1
  var target = String(id)
  for (var i = 0; i < list.length; i++) {
    if (String(list[i]) === target) return i
  }
  return -1
}

function orderCameras(cameras, hiddenIds, pinnedIds) {
  if (!cameras || !cameras.length) return []
  var hidden = hiddenIds || []
  var pinned = pinnedIds || []
  var result = []
  for (var i = 0; i < cameras.length; i++) {
    var cam = cameras[i]
    if (!cam || !cam.id) continue
    var isHidden = indexOfId(hidden, cam.id) >= 0
    var pinIndex = indexOfId(pinned, cam.id)
    result.push({
      id: String(cam.id),
      name: sanitizePlainText(cam.name || ("Camera " + cam.id), 64),
      room: sanitizePlainText(cam.room, 60),
      type: sanitizePlainText(cam.type || "Camera", 24),
      online: !!cam.online,
      hasSnapshot: !!cam.hasSnapshot,
      hasRtsp: !!cam.hasRtsp,
      rtspReachable: !!cam.rtspReachable,
      hasMotion: !!cam.hasMotion,
      motionDetected: !!cam.motionDetected,
      resolution: shortResolution(cam.resolution || ""),
      codec: sanitizePlainText(cam.codec || "", 32),
      snapshotPath: String(cam.snapshotPath || ""),
      snapshotTs: Number(cam.snapshotTs || 0),
      hidden: isHidden,
      pinned: pinIndex >= 0,
      pinRank: pinIndex >= 0 ? pinIndex : 9999
    })
  }
  result.sort(function(a, b) {
    if (a.pinRank !== b.pinRank) return a.pinRank - b.pinRank
    var aActive = a.online && a.resolution !== "" ? 1 : 0
    var bActive = b.online && b.resolution !== "" ? 1 : 0
    if (aActive !== bActive) return bActive - aActive
    if (a.online !== b.online) return a.online ? -1 : 1
    return a.name.toLowerCase().localeCompare(b.name.toLowerCase())
  })
  return result
}

function findCamera(cameras, cameraId) {
  if (!cameras || !cameras.length) return null
  var target = String(cameraId)
  for (var i = 0; i < cameras.length; i++) {
    if (cameras[i] && String(cameras[i].id) === target) return cameras[i]
  }
  return null
}

function findPip(pips, cameraId) {
  if (!pips || !pips.length) return null
  var target = String(cameraId)
  for (var i = 0; i < pips.length; i++) {
    if (pips[i] && String(pips[i].id) === target) return pips[i]
  }
  return null
}

function matchCamera(cameras, query) {
  var q = sanitizePlainText(query, 64).toLowerCase()
  if (!q || !cameras || !cameras.length) return null
  for (var i = 0; i < cameras.length; i++) {
    if (String(cameras[i].id).toLowerCase() === q) return cameras[i]
  }
  for (var j = 0; j < cameras.length; j++) {
    if (String(cameras[j].name || "").toLowerCase() === q) return cameras[j]
  }
  for (var k = 0; k < cameras.length; k++) {
    if (String(cameras[k].name || "").toLowerCase().indexOf(q) !== -1) return cameras[k]
  }
  return null
}

function toggleInList(list, id) {
  var next = []
  var target = String(id)
  var removed = false
  for (var i = 0; i < (list || []).length; i++) {
    var item = String(list[i])
    if (item === target) removed = true
    else next.push(item)
  }
  if (!removed) next.push(target)
  return next
}
