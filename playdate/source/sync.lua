-- Non-blocking launch & manual HTTPS sync for News Casino.
-- Follows Playdate SDK 3.1.2 rules:
--   * Never calls https.new() inside setEnabled or input/menu callbacks (permission yield requires update()).
--   * Bounds every conn:read() by getBytesAvailable() (<= 64 KB) and total byte cap.
--   * Closes connection & disables Wi-Fi BEFORE JSON decoding.
--   * Defers pool application to Lobby so active games never mutate mid-spin.

import "store"

Sync = {}

Sync.HOST = "remco28.github.io"
Sync.PORT = 443
Sync.PATH = "/news-casino/playdate.json"
Sync.REASON = "Sync daily News Casino stories"

Sync.MAX_BYTES = 400000
Sync.WIFI_TIMEOUT_MS = 22000
Sync.TOTAL_TIMEOUT_MS = 38000

Sync.state = "IDLE"     -- IDLE | REQUEST_WIFI | WAIT_WIFI | OPEN_HTTP | FETCHING | DECODE_PENDING
Sync.statusText = ""    -- Short human-readable badge for Lobby
Sync.conn = nil
Sync.chunks = nil
Sync.totalBytes = 0
Sync.rawBody = nil
Sync.attemptId = 0
Sync.startedMs = 0
Sync.wifiStartedMs = 0
Sync.wifiReady = false
Sync.wifiRequested = false
Sync.wifiErr = nil
Sync.requestDone = false
Sync.requestErr = nil

local function nowMs()
    return playdate.getCurrentTimeMilliseconds()
end

local function closeNetwork()
    if Sync.conn then
        pcall(function()
            Sync.conn:setRequestCallback(nil)
            Sync.conn:setRequestCompleteCallback(nil)
            Sync.conn:setConnectionClosedCallback(nil)
            Sync.conn:close()
        end)
        Sync.conn = nil
    end
    if Sync.wifiRequested and playdate.network and playdate.network.setEnabled then
        Sync.wifiRequested = false
        pcall(function()
            playdate.network.setEnabled(false)
        end)
    end
end

local function failSync(label)
    closeNetwork()
    Sync.chunks = nil
    Sync.rawBody = nil
    Sync.totalBytes = 0
    Sync.state = "IDLE"
    Sync.statusText = label or "Offline"
end

function Sync.abort(label)
    Sync.attemptId = Sync.attemptId + 1
    failSync(label or "")
end

-- Non-blocking teardown for gameWillTerminate(): never call blocking network close/setEnabled
-- while the OS or Windows Simulator is already shutting down.
function Sync.onTerminate()
    Sync.attemptId = Sync.attemptId + 1
    if Sync.conn then
        pcall(function()
            Sync.conn:setRequestCallback(nil)
            Sync.conn:setRequestCompleteCallback(nil)
            Sync.conn:setConnectionClosedCallback(nil)
        end)
        Sync.conn = nil
    end
    Sync.wifiRequested = false
    Sync.chunks = nil
    Sync.rawBody = nil
    Sync.state = "IDLE"
end

function Sync.isActive()
    return Sync.state ~= "IDLE"
end

-- Safe to call from anywhere (startup, button handler, System Menu) because it only sets state.
function Sync.request(manual)
    if Sync.state ~= "IDLE" then
        return false
    end
    if not playdate.network or not playdate.network.https then
        Sync.statusText = "No network API"
        return false
    end
    if not manual and not Store.shouldAutoSync() then
        Sync.statusText = "Cached"
        return false
    end

    Sync.attemptId = Sync.attemptId + 1
    Sync.startedMs = nowMs()
    Sync.wifiStartedMs = Sync.startedMs
    Sync.wifiReady = false
    Sync.wifiErr = nil
    Sync.requestDone = false
    Sync.requestErr = nil
    Sync.chunks = {}
    Sync.totalBytes = 0
    Sync.rawBody = nil
    Sync.statusText = "Syncing..."
    Sync.state = "REQUEST_WIFI"
    return true
end

local function drainAvailable(conn)
    while true do
        local avail = conn:getBytesAvailable()
        if not avail or avail <= 0 then
            return true
        end
        local toRead = math.min(avail, 65536)
        local chunk = conn:read(toRead)
        if not chunk or #chunk == 0 then
            return true
        end
        Sync.totalBytes = Sync.totalBytes + #chunk
        if Sync.totalBytes > Sync.MAX_BYTES then
            return false, "Feed too large"
        end
        Sync.chunks[#Sync.chunks + 1] = chunk
    end
end

local function validateFeedPayload(data)
    if type(data) ~= "table" then
        return false, "Invalid JSON"
    end
    local ver = tonumber(data.schema_version)
    if ver ~= 1 then
        return false, "Update app"
    end
    if type(data.stories) ~= "table" or #data.stories == 0 then
        return false, "Empty feed"
    end
    -- Reject older edition rollbacks if we already have a newer generated_at.
    if Store.edition and tonumber(Store.edition.generated_at) and tonumber(data.generated_at) then
        if tonumber(data.generated_at) < tonumber(Store.edition.generated_at) then
            return false, "Stale feed"
        end
    end
    return true, nil
end

-- Must be called once per frame from playdate.update().
-- canDecodeNow should be true in Lobby / idle screens so decoding never hitches a spin.
function Sync.update(canDecodeNow)
    if Sync.state == "IDLE" then
        return
    end

    local elapsed = nowMs() - Sync.startedMs
    if Sync.state ~= "DECODE_PENDING" and elapsed > Sync.TOTAL_TIMEOUT_MS then
        failSync("Sync timeout")
        return
    end

    if Sync.state == "REQUEST_WIFI" then
        local myAttempt = Sync.attemptId
        Sync.state = "WAIT_WIFI"
        Sync.wifiStartedMs = nowMs()
        Sync.wifiRequested = true
        playdate.network.setEnabled(true, function(err)
            if Sync.attemptId ~= myAttempt then
                return
            end
            if err then
                Sync.wifiErr = tostring(err)
            else
                Sync.wifiReady = true
            end
        end)
        return
    end

    if Sync.state == "WAIT_WIFI" then
        if Sync.wifiErr then
            failSync("Offline")
            return
        end
        if Sync.wifiReady then
            Sync.state = "OPEN_HTTP"
            return
        end
        if (nowMs() - Sync.wifiStartedMs) > Sync.WIFI_TIMEOUT_MS then
            failSync("Wi-Fi timeout")
        end
        return
    end

    if Sync.state == "OPEN_HTTP" then
        -- Called directly from playdate.update() so the OS permission coroutine yield works safely.
        local myAttempt = Sync.attemptId
        local conn = playdate.network.https.new(Sync.HOST, Sync.PORT, Sync.REASON)
        if not conn then
            failSync("Access denied")
            return
        end
        Sync.conn = conn
        conn:setConnectTimeout(12)
        conn:setReadTimeout(1)

        conn:setRequestCallback(function()
            if Sync.attemptId ~= myAttempt or not Sync.conn then
                return
            end
            local ok, err = drainAvailable(Sync.conn)
            if not ok then
                Sync.requestErr = err
                Sync.requestDone = true
            end
        end)

        conn:setRequestCompleteCallback(function()
            if Sync.attemptId ~= myAttempt then
                return
            end
            if Sync.conn then
                drainAvailable(Sync.conn)
            end
            Sync.requestDone = true
        end)

        conn:setConnectionClosedCallback(function()
            if Sync.attemptId ~= myAttempt then
                return
            end
            if Sync.conn then
                drainAvailable(Sync.conn)
            end
            Sync.requestDone = true
        end)

        local ok, getErr = conn:get(Sync.PATH, { ["Accept-Encoding"] = "identity" })
        if not ok then
            failSync("Request error")
            return
        end
        Sync.state = "FETCHING"
        return
    end

    if Sync.state == "FETCHING" then
        if not Sync.requestDone then
            return
        end

        local status = 0
        local connErr = Sync.requestErr
        if Sync.conn then
            drainAvailable(Sync.conn)
            status = Sync.conn:getResponseStatus() or 0
            if not connErr then
                connErr = Sync.conn:getError()
            end
        end

        -- Turn off Wi-Fi radio immediately before decoding JSON!
        closeNetwork()

        if connErr then
            failSync("Offline")
            return
        end
        if status ~= 200 then
            failSync("HTTP " .. tostring(status))
            return
        end
        if not Sync.chunks or #Sync.chunks == 0 then
            failSync("Empty response")
            return
        end

        Sync.rawBody = table.concat(Sync.chunks)
        Sync.chunks = nil
        Sync.state = "DECODE_PENDING"
        return
    end

    if Sync.state == "DECODE_PENDING" then
        if not canDecodeNow then
            return
        end
        local body = Sync.rawBody
        Sync.rawBody = nil
        Sync.state = "IDLE"

        local ok, data = pcall(json.decode, body)
        if not ok then
            Sync.statusText = "Bad JSON"
            return
        end
        local valid, reason = validateFeedPayload(data)
        if not valid then
            Sync.statusText = reason or "Bad feed"
            return
        end

        Store.stageSyncedEdition(data)
        Sync.statusText = "Synced"
    end
end

return Sync
