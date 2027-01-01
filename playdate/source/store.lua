-- Split persistence & unread pool manager for News Casino.
-- Edition cache lives in datastore ("stories"); dismissals append to tiny "dismissed.log".
-- Pruning of dismissed IDs uses validated server generated_at, never the device clock.

import "logic"

Store = {}

Store.STORIES_FILE = "stories"
Store.META_FILE = "meta"
Store.DISMISSED_LOG = "dismissed.log"
Store.DISMISSED_TMP = "dismissed.tmp"
Store.DISMISSED_NEW = "dismissed.new"
Store.DEMO_ASSET = "demo_stories.json"
Store.WEB_BASE_URL = "https://remco28.github.io/news-casino/"

Store.edition = nil          -- { schema_version, generated_at, edition_at, stories = [...] }
Store.isDemo = false         -- true when viewing in-memory Demo Wire (never overwrites live cache)
Store.meta = {
    last_sync = 0,
    shoe_mode = "daily",     -- "daily" | "back"
}
Store.metaDirty = false
Store.dismissed = {}         -- { [id] = true } persisted live dismissals
Store.demoDismissed = {}     -- { [id] = true } ephemeral in-memory demo dismissals
Store.dismissedLogHasUndos = false
Store.lastDismissedId = nil
Store.demoLastDismissedId = nil
Store.pendingEdition = nil   -- staged by sync.lua, applied safely when returning to Lobby
Store.pendingFetchedAt = nil

Store.dailyPool = {}
Store.backPool = {}
Store.latestEditionDate = nil

local function activeDismissedMap()
    return Store.isDemo and Store.demoDismissed or Store.dismissed
end

function Store.unixNow()
    local sec = playdate.getSecondsSinceEpoch()
    return sec + Logic.PLAYDATE_EPOCH_OFFSET
end

local function readDismissedFileLines(path)
    local f = playdate.file.open(path, playdate.file.kFileRead)
    if not f then
        return nil
    end
    local lines = {}
    while true do
        local line = f:readline()
        if not line then
            break
        end
        local trimmed = line:match("^%s*(.-)%s*$")
        if trimmed and #trimmed > 0 then
            lines[#lines + 1] = trimmed
        end
    end
    f:close()
    return lines
end

local function applyDismissedLines(lines)
    for i = 1, #lines do
        local trimmed = lines[i]
        if trimmed ~= "#END" then
            local undoId = trimmed:match("^UNDO:(.+)$")
            if undoId then
                Store.dismissed[undoId] = nil
                Store.dismissedLogHasUndos = true
            else
                Store.dismissed[trimmed] = true
            end
        end
    end
end

local function loadDismissedLog()
    Store.dismissed = {}
    Store.dismissedLogHasUndos = false

    -- Replay complete shadow files first (only if finalized with #END), then live dismissed.log.
    local tmpLines = readDismissedFileLines(Store.DISMISSED_TMP)
    local tmpValid = (tmpLines ~= nil and #tmpLines > 0 and tmpLines[#tmpLines] == "#END")
    local newLines = readDismissedFileLines(Store.DISMISSED_NEW)
    local newValid = (newLines ~= nil and #newLines > 0 and newLines[#newLines] == "#END")
    local logLines = readDismissedFileLines(Store.DISMISSED_LOG)

    if tmpValid then
        applyDismissedLines(tmpLines)
    elseif tmpLines ~= nil then
        pcall(function() playdate.file.delete(Store.DISMISSED_TMP) end)
    end
    if newValid then
        applyDismissedLines(newLines)
    elseif newLines ~= nil then
        pcall(function() playdate.file.delete(Store.DISMISSED_NEW) end)
    end
    if logLines then
        applyDismissedLines(logLines)
    end

    if tmpValid or newValid then
        -- Schedule clean compaction on next sync to consolidate shadow files back into dismissed.log.
        Store.dismissedLogHasUndos = true
    end
end

local function writeShadowFile(path, keptList)
    local f = playdate.file.open(path, playdate.file.kFileWrite)
    if not f then
        return false
    end
    local writeOk = true
    for i = 1, #keptList do
        local payload = keptList[i] .. "\n"
        local written = f:write(payload)
        if type(written) ~= "number" or written ~= #payload then
            writeOk = false
            break
        end
    end
    if writeOk then
        local trailer = "#END\n"
        local written = f:write(trailer)
        if type(written) ~= "number" or written ~= #trailer then
            writeOk = false
        end
    end
    f:close()
    if not writeOk then
        pcall(function() playdate.file.delete(path) end)
    end
    return writeOk
end

local function appendDismissedLine(text)
    local f = playdate.file.open(Store.DISMISSED_LOG, playdate.file.kFileAppend)
    if not f then
        return false
    end
    local payload = text .. "\n"
    local written = f:write(payload)
    f:close()
    return type(written) == "number" and written == #payload
end

local function rewriteDismissedLog(serverGeneratedAt)
    local pruned = {}
    local keptList = {}
    local droppedCount = 0
    for id, isDismissed in pairs(Store.dismissed) do
        if isDismissed then
            local keep = true
            if type(serverGeneratedAt) == "number" and serverGeneratedAt > Logic.MIN_VALID_UNIX_TS then
                local approx = Logic.storyIdDateApproxUnix(id)
                if approx and (serverGeneratedAt - approx) > Logic.PRUNE_SEEN_SEC then
                    keep = false
                end
            end
            if keep then
                pruned[id] = true
                keptList[#keptList + 1] = id
            else
                droppedCount = droppedCount + 1
            end
        end
    end

    -- Skip rewriting flash if nothing changed and no UNDO/recovery state needs compaction.
    if droppedCount == 0 and not Store.dismissedLogHasUndos then
        return
    end

    -- Write to dismissed.new first so any existing dismissed.tmp / dismissed.log stays intact on failure.
    local targetTmp = Store.DISMISSED_TMP
    local existingTmp = readDismissedFileLines(Store.DISMISSED_TMP)
    if existingTmp ~= nil then
        targetTmp = Store.DISMISSED_NEW
    end

    if not writeShadowFile(targetTmp, keptList) then
        return
    end

    pcall(function() playdate.file.delete(Store.DISMISSED_LOG) end)
    local renamed = false
    pcall(function()
        renamed = playdate.file.rename(targetTmp, Store.DISMISSED_LOG)
    end)
    if renamed then
        if targetTmp == Store.DISMISSED_NEW then
            pcall(function() playdate.file.delete(Store.DISMISSED_TMP) end)
        end
        Store.dismissed = pruned
        Store.dismissedLogHasUndos = false
    else
        -- Keep finalized shadow file on disk for boot merge recovery and retry next sync.
        Store.dismissed = pruned
        Store.dismissedLogHasUndos = true
    end
end

function Store.saveMeta(force)
    if not force and not Store.metaDirty then
        return
    end
    Store.metaDirty = false
    pcall(playdate.datastore.write, Store.meta, Store.META_FILE, false)
end

function Store.rebuildPools()
    local stories = (Store.edition and Store.edition.stories) or {}
    -- Demo Wire stories stay in-memory and never expire after 14 days.
    local nowForExpiry = Store.isDemo and 0 or Store.unixNow()
    Store.dailyPool, Store.backPool, Store.latestEditionDate =
        Logic.partitionPools(stories, activeDismissedMap(), nowForExpiry)
end

function Store.init()
    local okMeta, savedMeta = pcall(playdate.datastore.read, Store.META_FILE)
    if okMeta and type(savedMeta) == "table" then
        Store.meta.last_sync = tonumber(savedMeta.last_sync) or 0
        if savedMeta.shoe_mode == "daily" or savedMeta.shoe_mode == "back" then
            Store.meta.shoe_mode = savedMeta.shoe_mode
        end
    end

    local okEd, savedEdition = pcall(playdate.datastore.read, Store.STORIES_FILE)
    if okEd and Logic.validateEdition(savedEdition) then
        Store.edition = savedEdition
    else
        Store.edition = nil
    end

    Store.isDemo = false
    Store.demoDismissed = {}
    loadDismissedLog()
    Store.rebuildPools()
    if Store.meta.shoe_mode == "back" and #Store.backPool == 0 then
        Store.meta.shoe_mode = "daily"
        Store.metaDirty = true
        Store.saveMeta(true)
    end
end

function Store.loadDemoEdition()
    local f = playdate.file.open(Store.DEMO_ASSET, playdate.file.kFileRead)
    if not f then
        return false
    end
    local raw = f:read(400000)
    f:close()
    if not raw or #raw == 0 then
        return false
    end
    local ok, data = pcall(json.decode, raw)
    if not ok or not Logic.validateEdition(data) then
        return false
    end
    -- Keep Demo Wire strictly in memory: never overwrite live stories datastore or last_sync.
    Store.edition = data
    Store.isDemo = true
    Store.demoDismissed = {}
    Store.demoLastDismissedId = nil
    Store.meta.shoe_mode = "daily"
    Store.rebuildPools()
    return true
end

function Store.stageSyncedEdition(data, fetchedAt)
    Store.pendingEdition = data
    Store.pendingFetchedAt = fetchedAt or Store.unixNow()
end

function Store.hasPendingEdition()
    return Store.pendingEdition ~= nil
end

-- Apply staged network edition safely (called from Lobby or between rounds).
-- Returns (applied, needsFollowupRefresh) where needsFollowupRefresh is true ONLY when
-- a deferred download aged past the cooldown under a plausible device clock (prevents R2 loop).
function Store.applyPendingEdition()
    if not Store.pendingEdition then
        return false, false
    end
    local data = Store.pendingEdition
    local fetchedAt = Store.pendingFetchedAt
    Store.pendingEdition = nil
    Store.pendingFetchedAt = nil

    local wasDemo = Store.isDemo
    local prevDate = wasDemo and nil or Store.latestEditionDate
    Store.isDemo = false
    Store.demoDismissed = {}
    Store.demoLastDismissedId = nil

    Store.edition = data
    playdate.datastore.write(data, Store.STORIES_FILE, false)
    local now = Store.unixNow()
    Store.meta.last_sync = fetchedAt or now

    -- Compact dismissed.log strictly against the server's generated_at timestamp.
    rewriteDismissedLog(tonumber(data.generated_at))

    -- Preserve live Undo across live-to-live refreshes if the story wasn't pruned (R3).
    if Store.lastDismissedId and not Store.dismissed[Store.lastDismissedId] then
        Store.lastDismissedId = nil
    end

    Store.rebuildPools()

    -- Automatically return to Today's Wire when a new edition date arrives or Back Issues is empty.
    if Store.latestEditionDate ~= prevDate or (Store.meta.shoe_mode == "back" and #Store.backPool == 0) then
        Store.meta.shoe_mode = "daily"
    end
    Store.metaDirty = true
    Store.saveMeta(true)

    local needsFollowupRefresh = (
        Logic.isClockPlausible(now)
        and type(fetchedAt) == "number"
        and Logic.isClockPlausible(fetchedAt)
        and (now - fetchedAt) >= Logic.SYNC_COOLDOWN_SEC
    )
    return true, needsFollowupRefresh
end

function Store.hasEdition()
    return Store.edition ~= nil and type(Store.edition.stories) == "table" and #Store.edition.stories > 0
end

function Store.hasLiveEdition()
    return (not Store.isDemo) and Store.hasEdition()
end

function Store.hasEverSynced()
    return Store.hasEdition()
end

function Store.getShoeMode()
    return Store.meta.shoe_mode
end

function Store.setShoeMode(mode)
    if mode == "daily" or mode == "back" then
        if Store.meta.shoe_mode ~= mode then
            Store.meta.shoe_mode = mode
            if not Store.isDemo then
                Store.metaDirty = true
                Store.saveMeta(true)
            end
        end
    end
end

function Store.getActivePool()
    if Store.meta.shoe_mode == "back" then
        return Store.backPool
    end
    return Store.dailyPool
end

function Store.getDailyCount()
    return #Store.dailyPool
end

function Store.getBackCount()
    return #Store.backPool
end

function Store.getTotalUnreadCount()
    return #Store.dailyPool + #Store.backPool
end

function Store.getEditionAgeText()
    if not Store.edition or Store.isDemo then
        return nil
    end
    local edAt = tonumber(Store.edition.edition_at) or tonumber(Store.edition.generated_at) or 0
    if edAt <= 0 then
        return nil
    end
    local now = Store.unixNow()
    if not Logic.isClockPlausible(now) then
        return nil
    end
    local diff = now - edAt
    if diff > Logic.STALE_EDITION_SEC then
        local days = math.max(1, math.floor(diff / 86400))
        return "Edition " .. days .. "d old"
    end
    return nil
end

function Store.shouldAutoSync()
    if not Store.hasLiveEdition() then
        return true
    end
    local now = Store.unixNow()
    if not Logic.isClockPlausible(now) then
        return true
    end
    local diff = now - (Store.meta.last_sync or 0)
    return diff < 0 or diff >= Logic.SYNC_COOLDOWN_SEC
end

function Store.isStoryStillValid(story)
    if type(story) ~= "table" or type(story.id) ~= "string" then
        return false
    end
    local dmap = activeDismissedMap()
    if dmap[story.id] then
        return false
    end
    if Store.isDemo then
        return true
    end
    return not Logic.isStoryExpired(story, Store.unixNow())
end

function Store.dismissStory(storyId)
    if type(storyId) ~= "string" or #storyId == 0 then
        return false
    end
    local dmap = activeDismissedMap()
    if dmap[storyId] then
        return true
    end
    if not Store.isDemo then
        if not appendDismissedLine(storyId) then
            return false
        end
    end
    dmap[storyId] = true
    if Store.isDemo then
        Store.demoLastDismissedId = storyId
    else
        Store.lastDismissedId = storyId
    end
    Store.rebuildPools()
    return true
end

function Store.canUndoDismiss()
    local dmap = activeDismissedMap()
    local undoTarget = Store.isDemo and Store.demoLastDismissedId or Store.lastDismissedId
    return undoTarget ~= nil and dmap[undoTarget] == true
end

function Store.undoLastDismiss()
    if not Store.canUndoDismiss() then
        return false
    end
    local id = Store.isDemo and Store.demoLastDismissedId or Store.lastDismissedId
    local dmap = activeDismissedMap()
    if not Store.isDemo then
        if not appendDismissedLine("UNDO:" .. id) then
            return false
        end
        Store.dismissedLogHasUndos = true
        Store.lastDismissedId = nil
    else
        Store.demoLastDismissedId = nil
    end
    dmap[id] = nil
    Store.rebuildPools()
    return true
end

function Store.pickRandomStoryFromTopic(pool, topic, avoidId)
    local matches = {}
    for i = 1, #pool do
        local s = pool[i]
        if Store.isStoryStillValid(s) and (topic == nil or s.topic == topic) then
            matches[#matches + 1] = s
        end
    end
    if #matches == 0 then
        return nil
    end
    if #matches == 1 then
        return matches[1]
    end
    -- Avoid immediately re-dealing a story the player just chose "Keep Unread" on.
    local filtered = {}
    for i = 1, #matches do
        if matches[i].id ~= avoidId then
            filtered[#filtered + 1] = matches[i]
        end
    end
    local source = (#filtered > 0) and filtered or matches
    return source[math.random(1, #source)]
end

function Store.getStoryUrl(storyId)
    return Store.WEB_BASE_URL .. "#" .. tostring(storyId)
end

return Store
