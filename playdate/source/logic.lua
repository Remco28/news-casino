-- Pure logic module (no Playdate SDK calls) for News Casino.
-- Shared by store, games, reader, and desktop Lua unit tests.

Logic = {}

Logic.PLAYDATE_EPOCH_OFFSET = 946684800 -- 1970-01-01 to 2000-01-01 UTC
Logic.MIN_VALID_UNIX_TS = 1735689600    -- 2025-01-01 UTC
Logic.MAX_VALID_UNIX_TS = 2208988800    -- 2040-01-01 UTC
Logic.RETENTION_SEC = 14 * 86400
Logic.PRUNE_SEEN_SEC = 21 * 86400
Logic.STALE_EDITION_SEC = 36 * 3600
Logic.SYNC_COOLDOWN_SEC = 4 * 3600

Logic.TOPICS = { "World", "Politics", "Tech", "Business", "Science", "Local" }

Logic.TOPIC_SHORT = {
    World = "WLD",
    Politics = "POL",
    Tech = "TCH",
    Business = "BIZ",
    Science = "SCI",
    Local = "LOC",
}

-- Balanced 2d6 Craps table across 36 total combinations:
-- World (7,3)=8, Politics (8,10)=8, Tech (6,11)=7,
-- Business (9)=4, Science (5)=4, Local (4)=3, Wildcard (2,12)=2.
Logic.CRAPS_SUM_TO_TOPIC = {
    [2] = "Wildcard",
    [3] = "World",
    [4] = "Local",
    [5] = "Science",
    [6] = "Tech",
    [7] = "World",
    [8] = "Politics",
    [9] = "Business",
    [10] = "Politics",
    [11] = "Tech",
    [12] = "Wildcard",
}

Logic.CRAPS_LEGEND = {
    { topic = "World",    short = "WLD", rolls = "7, 3" },
    { topic = "Politics", short = "POL", rolls = "8, 10" },
    { topic = "Tech",     short = "TCH", rolls = "6, 11" },
    { topic = "Business", short = "BIZ", rolls = "9" },
    { topic = "Science",  short = "SCI", rolls = "5" },
    { topic = "Local",    short = "LOC", rolls = "4" },
    { topic = "Wildcard", short = "WLD*", rolls = "2, 12" },
}

Logic.TOPIC_SET = {}
for i = 1, #Logic.TOPICS do
    Logic.TOPIC_SET[Logic.TOPICS[i]] = true
end

function Logic.isClockPlausible(unixTs)
    return type(unixTs) == "number"
        and unixTs >= Logic.MIN_VALID_UNIX_TS
        and unixTs <= Logic.MAX_VALID_UNIX_TS
end

-- Structural validation shared by network downloads, datastore startup, and demo loading (F24).
function Logic.validateEdition(data)
    if type(data) ~= "table" then
        return false, "Invalid JSON"
    end
    local ver = tonumber(data.schema_version)
    if ver ~= 1 then
        return false, "Update app"
    end
    local genAt = tonumber(data.generated_at)
    if not Logic.isClockPlausible(genAt) then
        return false, "Bad timestamp"
    end
    if type(data.stories) ~= "table" or #data.stories == 0 then
        return false, "Empty feed"
    end
    for i = 1, #data.stories do
        local s = data.stories[i]
        if type(s) ~= "table"
            or type(s.id) ~= "string" or #s.id == 0
            or type(s.topic) ~= "string" or not Logic.TOPIC_SET[s.topic]
            or type(s.headline) ~= "string" or #s.headline == 0
            or type(s.blurb) ~= "string"
            or type(s.timestamp) ~= "number" or s.timestamp <= 0
        then
            return false, "Bad story data"
        end
    end
    return true, nil
end

function Logic.escapeMarkup(str)
    if type(str) ~= "string" then
        return ""
    end
    -- Playdate graphics.drawText interprets * and _ as bold/italic toggles.
    local escaped = str:gsub("%*", "**"):gsub("_", "__")
    return escaped
end

function Logic.formatRelativeAge(storyTs, nowUnix)
    if not Logic.isClockPlausible(nowUnix) or type(storyTs) ~= "number" or storyTs <= 0 then
        return "Recent"
    end
    local diff = nowUnix - storyTs
    if diff < 0 then
        diff = 0
    end
    if diff < 3600 then
        local mins = math.max(1, math.floor(diff / 60))
        return mins .. "m ago"
    elseif diff < 86400 then
        return math.floor(diff / 3600) .. "h ago"
    else
        return math.floor(diff / 86400) .. "d ago"
    end
end

function Logic.isStoryExpired(story, nowUnix)
    if not Logic.isClockPlausible(nowUnix) then
        return false
    end
    if type(story.timestamp) ~= "number" or story.timestamp <= 0 then
        return false
    end
    return (nowUnix - story.timestamp) >= Logic.RETENTION_SEC
end

-- Determine the newest edition_date string present in the stories list.
function Logic.findLatestEditionDate(stories)
    if type(stories) ~= "table" then
        return nil
    end
    local latest = nil
    for i = 1, #stories do
        local s = stories[i]
        if type(s) == "table" then
            local d = s.edition_date
            if type(d) == "string" and (latest == nil or d > latest) then
                latest = d
            end
        end
    end
    return latest
end

-- Partition unread, unexpired stories into Today's Wire (newest edition_date) and Back Issues.
function Logic.partitionPools(stories, dismissedMap, nowUnix)
    local daily = {}
    local back = {}
    if type(stories) ~= "table" then
        return daily, back, nil
    end
    local latestDate = Logic.findLatestEditionDate(stories)

    for i = 1, #stories do
        local s = stories[i]
        if type(s) == "table" and type(s.id) == "string" and not dismissedMap[s.id] and not Logic.isStoryExpired(s, nowUnix) then
            if latestDate == nil or s.edition_date == latestDate then
                daily[#daily + 1] = s
            else
                back[#back + 1] = s
            end
        end
    end
    return daily, back, latestDate
end

function Logic.groupByTopic(pool)
    local byTopic = {}
    local activeTopics = {}
    for _, t in ipairs(Logic.TOPICS) do
        byTopic[t] = {}
    end
    for i = 1, #pool do
        local s = pool[i]
        local t = s.topic
        if byTopic[t] == nil then
            byTopic[t] = {}
        end
        local bucket = byTopic[t]
        bucket[#bucket + 1] = s
    end
    for _, t in ipairs(Logic.TOPICS) do
        if #byTopic[t] > 0 then
            activeTopics[#activeTopics + 1] = {
                topic = t,
                short = Logic.TOPIC_SHORT[t] or t:sub(1, 3):upper(),
                count = #byTopic[t],
                stories = byTopic[t],
            }
        end
    end
    return activeTopics, byTopic
end

-- Allocate 360 degrees across active topics with normalized minimum angle per slice.
-- Guarantees exact sum == 360.0 and contiguous boundaries.
function Logic.computeRouletteSlices(activeTopics, minDeg)
    local n = #activeTopics
    if n == 0 then
        return {}
    end
    if n == 1 then
        return {
            {
                topic = activeTopics[1].topic,
                short = activeTopics[1].short,
                count = activeTopics[1].count,
                startAngle = 0,
                endAngle = 360,
                span = 360,
            },
        }
    end

    local effectiveMin = math.min(minDeg or 28, 360 / n)
    local totalCount = 0
    for i = 1, n do
        totalCount = totalCount + activeTopics[i].count
    end
    local remaining = 360.0 - (effectiveMin * n)
    local slices = {}
    local cursor = 0.0

    for i = 1, n do
        local share = totalCount > 0 and (activeTopics[i].count / totalCount) or (1 / n)
        local span = effectiveMin + remaining * share
        local nextAngle = (i == n) and 360.0 or (cursor + span)
        slices[i] = {
            topic = activeTopics[i].topic,
            short = activeTopics[i].short,
            count = activeTopics[i].count,
            startAngle = cursor,
            endAngle = nextAngle,
            span = nextAngle - cursor,
        }
        cursor = nextAngle
    end
    return slices
end

-- Given a wheel rotation angle (clockwise degrees), find which slice sits under 12 o'clock (0 deg).
function Logic.sliceAtPointer(slices, wheelAngleDeg)
    if #slices == 0 then
        return nil
    end
    -- Pointer is at top (0 deg). When wheel rotates clockwise by wheelAngleDeg,
    -- the slice coordinate under the pointer is (-wheelAngleDeg) mod 360.
    local localAngle = (-wheelAngleDeg) % 360
    if localAngle < 0 then
        localAngle = localAngle + 360
    end
    for i = 1, #slices do
        local sl = slices[i]
        if localAngle >= sl.startAngle and localAngle < sl.endAngle then
            return sl, i
        end
    end
    return slices[#slices], #slices
end

-- Resolve a 2d6 Craps roll against the active topic map.
-- Returns { rolledTopic, resolvedTopic, isWildcard, fellBack }.
function Logic.resolveCrapsRoll(sum, byTopic, pool)
    local target = Logic.CRAPS_SUM_TO_TOPIC[sum] or "Wildcard"
    if target == "Wildcard" then
        return {
            rolledTopic = "Wildcard",
            resolvedTopic = nil,
            isWildcard = true,
            fellBack = false,
        }
    end
    local bucket = byTopic[target]
    if bucket and #bucket > 0 then
        return {
            rolledTopic = target,
            resolvedTopic = target,
            isWildcard = false,
            fellBack = false,
        }
    end
    -- Rolled topic is empty -> clean random Wildcard across remaining unread stories.
    return {
        rolledTopic = target,
        resolvedTopic = nil,
        isWildcard = true,
        fellBack = (#pool > 0),
    }
end

-- Resolve 3 slot reel topics.
-- Returns { kind = "jackpot" | "match" | "pick", topic = string|nil, reels = {t1,t2,t3} }.
function Logic.resolveSlotsOutcome(r1, r2, r3)
    if r1 == r2 and r2 == r3 then
        return { kind = "jackpot", topic = r1, reels = { r1, r2, r3 } }
    elseif r1 == r2 or r1 == r3 then
        return { kind = "match", topic = r1, reels = { r1, r2, r3 } }
    elseif r2 == r3 then
        return { kind = "match", topic = r2, reels = { r1, r2, r3 } }
    else
        return { kind = "pick", topic = nil, reels = { r1, r2, r3 } }
    end
end

-- Parse a story ID prefix YYMMDD into an approximate UTC Unix timestamp for server-anchored pruning.
function Logic.storyIdDateApproxUnix(storyId)
    if type(storyId) ~= "string" then
        return nil
    end
    local yy, mm, dd = storyId:match("^(%d%d)(%d%d)(%d%d)%-")
    if not yy then
        return nil
    end
    local year = 2000 + tonumber(yy)
    local month = tonumber(mm)
    local day = tonumber(dd)
    if not year or not month or not day or month < 1 or month > 12 or day < 1 or day > 31 then
        return nil
    end
    -- Approximate days since 1970-01-01 (accurate within 1-2 days, plenty for 21-day prune).
    local y = year - 1970
    local leapDays = math.floor((year - 1969) / 4)
    local monthDays = { 0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334 }
    local days = y * 365 + leapDays + monthDays[month] + (day - 1)
    return days * 86400
end

return Logic
