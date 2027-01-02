-- Floating PiP UX controls (hover close button, no right-click menu),
-- lazy audio teardown, and automatic RTSP reconnect.
-- Bundled with Omarchy Scrypted; loaded via mpv --script without exposing stream URLs in argv.

local last_url = nil
local retry_delay = 2
local retry_timer = nil

local close_overlay = mp.create_osd_overlay("ass-events")
local hover_hide_timer = nil
local overlay_visible = false
local over_close = false
local last_mouse_x = -1
local last_mouse_y = -1

local function cancel_timer()
    if retry_timer ~= nil then
        retry_timer:kill()
        retry_timer = nil
    end
end

local function cancel_hover_timer()
    if hover_hide_timer ~= nil then
        hover_hide_timer:kill()
        hover_hide_timer = nil
    end
end

local function close_button_geometry(w, h)
    local size = math.floor(math.max(28, math.min(40, math.min(w, h) * 0.12)))
    local pad = math.floor(math.max(8, size * 0.3))
    local r = size / 2
    local cx = w - pad - r
    local cy = pad + r
    return cx, cy, r
end

local function round2(v)
    return math.floor(v * 2 + 0.5)
end

local function ass_circle_p2(r)
    local k = 0.55228475 * r
    return string.format(
        "m %d %d b %d %d %d %d %d %d b %d %d %d %d %d %d b %d %d %d %d %d %d b %d %d %d %d %d %d",
        round2(0), round2(-r),
        round2(k), round2(-r), round2(r), round2(-k), round2(r), round2(0),
        round2(r), round2(k), round2(k), round2(r), round2(0), round2(r),
        round2(-k), round2(r), round2(-r), round2(k), round2(-r), round2(0),
        round2(-r), round2(-k), round2(-k), round2(-r), round2(0), round2(-r)
    )
end

local function ass_cross_p2(a, t)
    local d = t * 0.70710678
    local bar1 = string.format(
        "m %d %d l %d %d %d %d %d %d",
        round2(-a - d), round2(-a + d),
        round2(-a + d), round2(-a - d),
        round2(a + d), round2(a - d),
        round2(a - d), round2(a + d)
    )
    local bar2 = string.format(
        "m %d %d l %d %d %d %d %d %d",
        round2(a - d), round2(-a - d),
        round2(a + d), round2(-a + d),
        round2(-a + d), round2(a + d),
        round2(-a - d), round2(a - d)
    )
    return bar1 .. " " .. bar2
end

local function hide_close_overlay()
    cancel_hover_timer()
    if overlay_visible then
        overlay_visible = false
        over_close = false
        close_overlay:remove()
    end
end

local function render_close_overlay()
    local dims = mp.get_property_native("osd-dimensions")
    if not dims or not dims.w or not dims.h or dims.w <= 0 or dims.h <= 0 then
        return
    end
    local w, h = dims.w, dims.h
    local cx, cy, r = close_button_geometry(w, h)
    local draw_r = over_close and (r + 1.5) or r
    local fill_color = over_close and "&H5C52E0&" or "&H1A1512&"
    local fill_alpha = over_close and "&H10&" or "&H38&"
    local rim_alpha = over_close and "&H40&" or "&H78&"
    local cross_alpha = over_close and "&H00&" or "&H10&"
    local arm = draw_r * 0.38
    local thick = math.max(1.2, draw_r * 0.11)

    close_overlay.res_x = w
    close_overlay.res_y = h
    close_overlay.data = table.concat({
        string.format(
            "{\\an5\\pos(%.1f,%.1f)\\1c%s\\1a%s\\3c&HFFFFFF&\\3a%s\\bord1.5\\shad0\\p2}%s{\\p0}",
            cx, cy, fill_color, fill_alpha, rim_alpha, ass_circle_p2(draw_r)
        ),
        string.format(
            "{\\an5\\pos(%.1f,%.1f)\\1c&HFFFFFF&\\1a%s\\bord0\\shad0\\p2}%s{\\p0}",
            cx, cy, cross_alpha, ass_cross_p2(arm, thick)
        ),
    }, "\n")
    overlay_visible = true
    close_overlay:update()
end

local function update_mouse(pos)
    if not pos or not pos.hover then
        hide_close_overlay()
        return
    end
    local dims = mp.get_property_native("osd-dimensions")
    if not dims or not dims.w or not dims.h or dims.w <= 0 or dims.h <= 0 then
        return
    end
    local mx = pos.x or -1
    local my = pos.y or -1
    local cx, cy, r = close_button_geometry(dims.w, dims.h)
    local hit_r = r + 4
    local dx = mx - cx
    local dy = my - cy
    local next_over = (dx * dx + dy * dy) <= (hit_r * hit_r)
    local moved = (mx ~= last_mouse_x) or (my ~= last_mouse_y)
    last_mouse_x = mx
    last_mouse_y = my

    local state_changed = (next_over ~= over_close) or (not overlay_visible)
    over_close = next_over
    if state_changed or moved then
        render_close_overlay()
    end

    cancel_hover_timer()
    if not over_close then
        hover_hide_timer = mp.add_timeout(2.5, function()
            hover_hide_timer = nil
            if not over_close then
                hide_close_overlay()
            end
        end)
    end
end

mp.observe_property("mouse-pos", "native", function(_, pos)
    update_mouse(pos)
end)

mp.observe_property("osd-dimensions", "native", function()
    if overlay_visible then
        render_close_overlay()
    end
end)

-- Disable mpv's built-in tiny right-click context menu on PiP windows.
mp.add_forced_key_binding("MBTN_RIGHT", "scrypted-pip-no-rclick", function() end)

-- Left-click on the popped-out X button closes the PiP window immediately.
mp.add_forced_key_binding("MBTN_LEFT", "scrypted-pip-click", function()
    local pos = mp.get_property_native("mouse-pos")
    if pos and pos.hover then
        local dims = mp.get_property_native("osd-dimensions")
        if dims and dims.w and dims.h and dims.w > 0 and dims.h > 0 then
            local cx, cy, r = close_button_geometry(dims.w, dims.h)
            local hit_r = r + 4
            local dx = (pos.x or -1) - cx
            local dy = (pos.y or -1) - cy
            if (dx * dx + dy * dy) <= (hit_r * hit_r) then
                mp.command("quit")
                return
            end
        end
    end
end)

mp.add_forced_key_binding("MBTN_LEFT_DBL", "scrypted-pip-dblclick", function()
    mp.commandv("cycle", "fullscreen")
end)

mp.add_forced_key_binding("ESC", "scrypted-pip-esc", function()
    if mp.get_property_bool("fullscreen") then
        mp.set_property_bool("fullscreen", false)
    else
        mp.command("quit")
    end
end)

-- Keep lazy audio teardown in sync when the user presses 'm' inside mpv:
-- muted => aid=no (releases audio decoder & PipeWire stream); unmuted => aid=auto.
mp.observe_property("mute", "bool", function(_, muted)
    if muted == nil then
        return
    end
    if muted then
        if mp.get_property("aid") ~= "no" then
            mp.set_property("aid", "no")
        end
    else
        if mp.get_property("aid") == "no" then
            mp.set_property("aid", "auto")
        end
    end
end)

mp.register_event("start-file", function()
    cancel_timer()
    local path = mp.get_property("path")
    if path and path ~= "" then
        last_url = path
    end
end)

mp.register_event("file-loaded", function()
    cancel_timer()
    retry_delay = 2
end)

mp.register_event("end-file", function(ev)
    if not ev then
        return
    end
    -- Reconnect only on unexpected EOF or stream error for RTSP streams.
    if ev.reason ~= "eof" and ev.reason ~= "error" then
        cancel_timer()
        return
    end
    if not last_url or not last_url:match("^rtsps?://") then
        return
    end
    cancel_timer()
    local wait_s = retry_delay
    retry_delay = math.min(retry_delay * 2, 10)
    mp.osd_message(string.format("Reconnecting in %ds...", wait_s), math.min(wait_s, 3))
    retry_timer = mp.add_timeout(wait_s, function()
        retry_timer = nil
        if last_url and last_url ~= "" then
            mp.commandv("loadfile", last_url, "replace")
        end
    end)
end)
