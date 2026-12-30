-- Split persistence & unread pool manager for News Casino.
-- Edition cache lives in datastore ("stories"); dismissals append to tiny "dismissed.log".
-- Pruning of dismissed IDs uses validated server generated_at, never the device clock.

import "logic"

Store = {}

Store.STORIES_FILE = "stories"
Store.META_FILE = "meta"
Store.DISMISSED_LOG = "dismissed.log"
Store.DEMO_ASSET = "demo_stories.json"
Store.WEB_BASE_URL = "https://remco28.github.io/news-casino/"

Store.edition = nil          -- { schema_version, generated_at, edition_at, stories = [...] }
Store.meta = {
    last_sync = 0,
    shoe_mode = "daily",     -- "daily" | "back"
}
Store.dismissed = {}         -- { [id] = true }
Store.lastDismissedId = nil
Store.pendingEdition = nil   -- staged by sync.lua, applied safely when returning to Lobby

Store.dailyPool = {}
Store.backPool = {}
Store.latestEditionDate = nil

function Store.unixNow()
    local sec = playdate.getSecondsSinceEpoch()
    return sec + Logic.PLAYDATE_EPOCH_OFFSET
end

local function loadDismissedLog()
    Store.dismissed = {}
    local f = playdate.file.open(Store.DISMISSED_LOG, playdate.file.kFileRead)
    if not f then
        return
    end
    while true do
        local line = f:readline()
        if not line then
            break
        end
        local trimmed = line:match("^%s*(.-)%s*$")
        if trimmed and #trimmed > 0 then
            local undoId = trimmed:match("^UNDO:(.+)$")
            if undoId then
                Store.dismissed[undoId] = nil
            else
                Store.dismissed[trimmed] = true
            end
        end
    end
    f:close()
end

local function appendDismissedLine(text)
    local f = playdate.file.open(Store.DISMISSED_LOG, playdate.file.kFileAppend)
    if not f then
        return false
    end
    f:write(text .. "\n")
    f:close()
    return true
end

local function rewriteDismissedLog(serverGeneratedAt)
    local f = playdate.file.open(Store.DISMISSED_LOG, playdate.file.kFileWrite)
    if not f then
        return
    end
    local pruned = {}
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
                f:write(id .. "\n")
            end
        end
    end
    f:close()
    Store.dismissed = pruned
end

function Store.saveMeta()
    playdate.datastore.write(Store.meta, Store.META_FILE, false)
end

function Store.rebuildPools()
    local stories = (Store.edition and Store.edition.stories) or {}
    Store.dailyPool, Store.backPool, Store.latestEditionDate =
        Logic.partitionPools(stories, Store.dismissed, Store.unixNow())
end

function Store.init()
    local savedMeta = playdate.datastore.read(Store.META_FILE)
    if type(savedMeta) == "table" then
        Store.meta.last_sync = tonumber(savedMeta.last_sync) or 0
        if savedMeta.shoe_mode == "daily" or savedMeta.shoe_mode == "back" then
            Store.meta.shoe_mode = savedMeta.shoe_mode
        end
    end

    local savedEdition = playdate.datastore.read(Store.STORIES_FILE)
    if type(savedEdition) == "table" and type(savedEdition.stories) == "table" then
        Store.edition = savedEdition
    else
        Store.edition = nil
    end

    loadDismissedLog()
    Store.rebuildPools()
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
    if not ok or type(data) ~= "table" or type(data.stories) ~= "table" or #data.stories == 0 then
        return false
    end
    Store.edition = data
    playdate.datastore.write(data, Store.STORIES_FILE, false)
    Store.meta.last_sync = Store.unixNow()
    Store.saveMeta()
    Store.rebuildPools()
    return true
end

function Store.stageSyncedEdition(data)
    Store.pendingEdition = data
end

function Store.hasPendingEdition()
    return Store.pendingEdition ~= nil
end

-- Apply staged network edition safely (called from Lobby or between rounds).
function Store.applyPendingEdition()
    if not Store.pendingEdition then
        return false
    end
    local data = Store.pendingEdition
    Store.pendingEdition = nil

    Store.edition = data
    playdate.datastore.write(data, Store.STORIES_FILE, false)
    Store.meta.last_sync = Store.unixNow()
    Store.saveMeta()

    -- Compact dismissed.log strictly against the server's generated_at timestamp.
    rewriteDismissedLog(tonumber(data.generated_at))
    Store.rebuildPools()
    return true
end

function Store.hasEverSynced()
    return Store.edition ~= nil and type(Store.edition.stories) == "table" and #Store.edition.stories > 0
end

function Store.getShoeMode()
    return Store.meta.shoe_mode
end

function Store.setShoeMode(mode)
    if mode == "daily" or mode == "back" then
        Store.meta.shoe_mode = mode
        Store.saveMeta()
    end
end

function Store.getActivePool()
    if Store.meta.shoe_mode == "back" and #Store.backPool > 0 then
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
    if not Store.edition then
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
    if not Store.hasEverSynced() then
        return true
    end
    local now = Store.unixNow()
    if not Logic.isClockPlausible(now) then
        return true
    end
    return (now - (Store.meta.last_sync or 0)) >= Logic.SYNC_COOLDOWN_SEC
end

function Store.dismissStory(storyId)
    if type(storyId) ~= "string" or #storyId == 0 then
        return false
    end
    if Store.dismissed[storyId] then
        return true
    end
    Store.dismissed[storyId] = true
    Store.lastDismissedId = storyId
    appendDismissedLine(storyId)
    Store.rebuildPools()
    return true
end

function Store.canUndoDismiss()
    return Store.lastDismissedId ~= nil and Store.dismissed[Store.lastDismissedId] == true
end

function Store.undoLastDismiss()
    if not Store.canUndoDismiss() then
        return false
    end
    local id = Store.lastDismissedId
    Store.dismissed[id] = nil
    Store.lastDismissedId = nil
    appendDismissedLine("UNDO:" .. id)
    Store.rebuildPools()
    return true
end

function Store.pickRandomStoryFromTopic(pool, topic, avoidId)
    local matches = {}
    for i = 1, #pool do
        local s = pool[i]
        if (topic == nil or s.topic == topic) then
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
