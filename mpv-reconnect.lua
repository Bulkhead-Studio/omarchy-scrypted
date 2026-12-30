-- Automatic reconnect and lazy audio teardown for live RTSP PiP streams.
-- Bundled with Omarchy Scrypted; loaded via mpv --script without exposing stream URLs in argv.

local last_url = nil
local retry_delay = 2
local retry_timer = nil

local function cancel_timer()
    if retry_timer ~= nil then
        retry_timer:kill()
        retry_timer = nil
    end
end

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
    -- Reconnect only on unexpected EOF or stream error, not user stop/quit/replace.
    if ev.reason ~= "eof" and ev.reason ~= "error" then
        cancel_timer()
        return
    end
    if not last_url or last_url == "" then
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
